"""The file check of the Stop hook (`keep-files-that-helpers-write`).

Each case builds an invented Claude Code session on disk, main and helper transcripts with the structure that the
client writes, and runs the hook's own entry point on a Stop payload. No service is called.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter._hooks import evermatter_capture_nudge as capture
from evermatter._hooks import evermatter_retrieve_nudge as retrieve

FILES, CAPTURE, EPISODE = "[Evermatter file check]", "[Evermatter capture check]", "[Evermatter episode check]"
BEGAN = "2026-01-05T10:00:00.000Z"
#: A day before the session started, an hour after it, and a day after it.
BEFORE, EARLY, LATER = (datetime(2026, 1, *at, tzinfo=UTC).timestamp() for at in ((4, 10), (5, 11), (6, 10)))
STATUS = "upload-0123456789abcdef"
#: What `save_source` with `upload` answers, and what the upload block prints when the send is saved or only held.
TICKET = {
    "outcome": "The file is not kept yet.",
    "send": {"url": "https://memory.example/upload", "ticket": "t"},
    "diagnostics": {"status": STATUS, "committed": False, "handoff_status": "handoff_prepared"},
}
#: A ticket for a file that a page also takes: it names that page before anything is sent.
PAGE_TICKET = {"status": STATUS, "page": "https://memory.example/send", "send": {}, "handoff_status": "handoff_prepared"}
SAVED = {"outcome": "Saved Tides.", "diagnostics": {
    "status": STATUS, "page": "Knowledge Base/Sources/tides.md", "ref": "evermatter://memory/00000000-0000-4000-8000-000000000001"}}
CITED = {"outcome": "Saved Tides.", "diagnostics": {"status": STATUS, "cite": "[[tides.md]]"}}
REUSED = {"outcome": "Already kept.", "diagnostics": {"status": STATUS, "state": "already_stored"}}
HELD = {"outcome": "The file is held.", "diagnostics": {"status": STATUS, "receipt": "pending"}}


def _stored(path: Path) -> dict:
    """What the upload block prints for evidence that `upload_files` issued a ticket for: a row that names no ticket."""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"path": "x", "stored_path": "x", "outcome": "stored", "hash": digest, "hash_algorithm": "sha256"}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _text(text: str) -> dict:
    return {"type": "text", "text": text}


class Session:
    """One invented session: `work` is a plain folder, `transcript` the main transcript beside its helpers."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        self.monkeypatch, self.capsys, self.messages = monkeypatch, capsys, 0
        self.work = root / "work"
        self.transcript = root / "client" / "project" / "session-files.jsonl"
        self.list = self.transcript.with_suffix("") / "evermatter-files.json"
        for folder in (self.work, self.transcript.parent, root / "home"):
            folder.mkdir(parents=True)
        for name, value in {
            "HOME": str(root / "home"),
            "EVERMATTER_HOOK_HOME": str(root / "state"),
            "EVERMATTER_HOOK_CLIENT": "claude",
            "EVERMATTER_CONFIG_PATH": str(root / "config.json"),
            "EVERMATTER_PROMINENCE": "balanced",
            "EVERMATTER_RETRIEVE_INJECT": "working-set",
            "EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC": "0",
            "EVERMATTER_EPISODE_ASK_TURNS": "0",
        }.items():
            monkeypatch.setenv(name, value)
        for name in ("_LOOK_ENDS", "_FILE_CHECK_ENDS"):
            monkeypatch.setattr(capture, name, 60.0)  # a loaded test machine
        self.say(self.transcript, "user", _text("Please look into the tides."), at=BEGAN)

    def file(self, name: str, text: str = "", *, age: float = 0) -> Path:
        path = self.work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text or f"About {name}.", encoding="utf-8")
        os.utime(path, (time.time() - age,) * 2)
        return path

    def created(self, times: dict[Path, float]) -> None:
        """Give files a creation time. Each other file has none that is known."""
        self.monkeypatch.setattr(capture, "_created", lambda path, info: times.get(Path(path), 0.0))

    def say(self, path: Path, role: str, *blocks: dict, at: str = "") -> None:
        """Add one message as the client does: a row for each block, all with the message's id."""
        self.messages += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as stream:
            for block in blocks:
                stream.write(json.dumps({
                    "type": role, "timestamp": at or _now(), "cwd": str(self.work),
                    "message": {"id": f"m{self.messages}", "role": role, "content": [block]}}) + "\n")

    def helper(self, name: str, *report: dict, run: str = "") -> Path:
        """A helper that began at `BEGAN`, wrote with a shell command and ended with `report`."""
        path = self.transcript.with_suffix("") / "subagents" / run / f"agent-{name}.jsonl"
        self.say(path, "user", _text("Look into the tides."), at=BEGAN)
        self.say(path, "assistant", {"type": "tool_use", "id": "w", "name": "Bash", "input": {"command": "cat > x"}})
        self.say(path, "user", {"type": "tool_result", "tool_use_id": "w", "content": "ok"})
        self.say(path, "assistant", *report)
        return path

    def call(self, tool: str, tool_input: dict, result: object, path: Path | None = None) -> None:
        """A tool call with its result, in the main transcript unless `path` says otherwise."""
        key = f"c{self.messages}"
        text = result if isinstance(result, str) else json.dumps(result)
        self.say(path or self.transcript, "assistant", {"type": "tool_use", "id": key, "name": tool, "input": tool_input})
        self.say(path or self.transcript, "user", {"type": "tool_result", "tool_use_id": key, "content": [_text(text)]})

    def ticket(self, path: Path, reply: dict = TICKET) -> None:
        self.call("mcp__evermatter__save_source", {"title": "Tides", "upload": {"path": str(path)}}, reply)

    def stop(self, reply: str = "Done.", *, running: tuple[str, ...] = (), kind: str = "subagent", **event: object) -> str:
        """The text that this Stop sends back to the agent, or `""`."""
        tasks = [{"id": name, "type": kind, "status": "running", "description": "d", "agent_type": "a"} for name in running]
        payload = {"session_id": "s", "transcript_path": str(self.transcript), "last_assistant_message": reply,
                   "stop_hook_active": False, "background_tasks": tasks, **event}
        self.monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        self.monkeypatch.setattr(capture, "_STARTED", time.monotonic())  # each Stop is a process of its own
        assert capture.main([]) == 0
        out = self.capsys.readouterr().out
        return json.loads(out)["reason"] if out else ""

    def listed(self) -> dict[str, dict]:
        """The rows of the list file by file name, without the last row, the check's own memory."""
        return {Path(row["path"]).name: row for row in json.loads(self.list.read_text("utf-8"))[:-1]}


@pytest.fixture
def session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Session:
    return Session(tmp_path, monkeypatch, capsys)


@pytest.mark.parametrize("envelope", ["text", "hand-back tool", "fixed output shape", "main reply"])
def test_a_file_counts_from_each_kind_of_report(session: Session, envelope: str) -> None:
    path = str(session.file("tides.md"))
    if envelope == "text":
        session.helper("a", _text(f"保存先（{path}）。"))
    elif envelope == "hand-back tool":
        session.helper("a", {"type": "tool_use", "id": "h", "name": "HandBack", "input": {"message": f"See {path}:12."}})
    elif envelope == "fixed output shape":
        session.helper("a", {"type": "tool_use", "id": "h", "name": "Output", "input": {"files": [{"at": path}]}},
                       run="workflows/run-1")

    reminder = session.stop(f"I wrote {path}." if envelope == "main reply" else "Both agree.")

    assert reminder.startswith(FILES) and '"tides.md"' in reminder and str(session.list) in reminder
    row = session.listed()["tides.md"]
    assert row == {
        "path": path, "since": row["since"], "changed": os.stat(path).st_mtime, "sha256": hashlib.sha256(b"About tides.md.").hexdigest(), "named": 1, "kept": False,
        "main": envelope == "main reply"}


def test_a_report_in_two_rows_counts_whole_and_an_earlier_message_does_not(session: Session) -> None:
    draft, tides, gauges = (session.file(f"{name}/{name}.md") for name in ("draft", "tides", "gauges"))
    helper = session.helper("a", _text(f"First I read {draft}."))
    session.say(helper, "assistant", _text(f"See {tides}."),
                {"type": "tool_use", "id": "h", "name": "HandBack", "input": {"message": str(gauges)}})

    session.stop()

    assert set(session.listed()) == {"tides.md", "gauges.md"}


def test_a_bare_name_and_neighbours_of_its_type_count(session: Session) -> None:
    for name in ("out/tides.md", "out/gauges.md", "out/plot.py", "other/notes.md"):
        session.file(name)
    session.helper("a", _text(f"I wrote tides.md into {session.work}/out for you."))

    session.stop()

    assert set(session.listed()) == {"tides.md", "gauges.md"}


def test_an_input_a_project_file_and_a_hidden_file_do_not_count(session: Session) -> None:
    (session.work / "repo" / ".git").mkdir(parents=True)
    with open(session.file("huge/big.md"), "r+b") as big:
        big.truncate(32 * 1024 * 1024 + 1)
    left_out = [
        session.file("in/old.md", age=400 * 24 * 3600), session.file("repo/docs/plan.md"), session.file("dot/.notes.md"),
        session.file(".cache/kept.md"), session.file("huge/big.md.part", text=" ")]
    os.truncate(left_out.pop(), 0)
    left_out += [session.work / "huge" / "big.md", session.work / "huge" / "big.md.part", session.transcript]
    session.helper("a", _text("\n".join(map(str, left_out)) + f"\n{session.file('out/tides.md')}"))

    session.stop()

    assert set(session.listed()) == {"tides.md"}


@pytest.mark.parametrize("ticket", [TICKET, PAGE_TICKET], ids=["bound", "with a page"])
@pytest.mark.parametrize(
    "answer, saved",
    [(None, False), (HELD, False), (SAVED, True), (CITED, True), (REUSED, True),
     (f"Saved Tides.\ndiagnostics: {json.dumps(SAVED['diagnostics'])}", True)],
    ids=["not sent", "held", "saved", "saved as evidence", "already stored", "sender's two lines"],
)
def test_a_ticket_silences_both_checks_only_when_its_send_is_proven(
    session: Session, ticket: dict, answer: object, saved: bool
) -> None:
    path = session.file("tides.md")
    session.helper("a", _text(str(path)))
    session.call("Bash", {"command": "git push"}, "ok")
    session.ticket(path, ticket)
    if answer is not None:
        session.call("Bash", {"command": "send"}, answer)

    reminder = session.stop()

    assert (CAPTURE in reminder, FILES in reminder) == (not saved, not saved)
    assert session.listed()["tides.md"]["kept"] is saved


def test_a_codex_turn_with_only_a_ticket_keeps_the_capture_check(session: Session) -> None:
    """The gate serves every client: Codex names the tool and its output in rows of their own."""
    def turn(shell_output: str) -> str:
        items = [
            {"type": "function_call", "namespace": "mcp__evermatter__", "name": "save_source", "call_id": "1", "arguments": "{}"},
            {"type": "function_call_output", "call_id": "1", "output": "Output:\n" + json.dumps({"content": [_text(json.dumps(TICKET))]})},
            {"type": "function_call", "name": "exec_command", "call_id": "2", "arguments": json.dumps({"cmd": "git push"})},
            {"type": "function_call_output", "call_id": "2", "output": f"Process exited with code 0\nOutput:\n{shell_output}"}]
        session.transcript.write_text("\n".join(json.dumps({"type": "response_item", "payload": item}) for item in items), "utf-8")
        return session.stop()

    session.monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "codex")
    assert turn("ok").startswith(CAPTURE)
    assert turn(f"Saved Tides.\ndiagnostics: {json.dumps(SAVED['diagnostics'])}") == ""


@pytest.mark.parametrize("where", ["later stop", "helper", "continued stop", "digest"])
def test_a_proof_counts_wherever_it_appears(session: Session, where: str) -> None:
    path = session.file("tides.md")
    helper = session.helper("a", _text(str(path)))
    if where == "digest":  # a save from file handles answers with the stored file's row
        row = {"file_id": "f", "outcome": "stored", "stored_path": "x", "hash": hashlib.sha256(path.read_bytes()).hexdigest()}
        session.call("mcp__evermatter__save_source", {"files": ["f"]}, {"files": [row]})
        assert session.stop() == ""
        return
    session.ticket(path)
    if where == "helper":
        session.call("Bash", {"command": "send"}, SAVED, helper)
        session.say(helper, "assistant", _text(str(path)))
    else:
        assert FILES in session.stop()
        session.call("Bash", {"command": "send"}, SAVED)

    assert session.stop(stop_hook_active=where == "continued stop") == ""
    assert session.listed()["tides.md"]["kept"] is True


def test_a_file_that_changed_after_its_send_is_not_proven(session: Session) -> None:
    path = session.file("tides.md")
    session.ticket(path)
    session.call("Bash", {"command": "send"}, SAVED)
    session.file("tides.md", "A new version.", age=-5)
    session.helper("a", _text(str(path)))

    assert FILES in session.stop()


@pytest.mark.parametrize("change", ["nothing", "bytes", "path"])
def test_an_unproven_file_is_named_at_two_stops_and_never_again(session: Session, change: str) -> None:
    path = session.file("log.md", "same")
    named = []
    for turn in range(4):
        if change == "bytes":
            path = session.file("log.md", f"line {turn}", age=-turn)
        elif change == "path":
            path.unlink()
            path = session.file(f"{turn}/log.md", "same")
        session.helper(f"h{turn}", _text(str(path)))
        named.append(FILES in session.stop())

    assert named == [True, True, False, False]


def test_a_continued_stop_names_nothing(session: Session) -> None:
    session.helper("a", _text(str(session.file("tides.md"))))

    assert session.stop(stop_hook_active=True) == ""
    assert [FILES in session.stop() for _ in range(3)] == [True, True, False]


def test_the_check_ignores_a_save_of_conclusions_and_the_cooldown(session: Session) -> None:
    session.monkeypatch.setenv("EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC", "3600")
    session.call("Bash", {"command": "git push"}, "ok")
    assert session.stop().startswith(CAPTURE)  # the cooldown starts here
    session.helper("a", _text(str(session.file("tides.md"))))
    session.say(session.transcript, "user", _text("Go on."))
    session.call("mcp__evermatter__create_note", {"title": "Tides"}, {"outcome": "Saved."})

    assert session.stop().startswith(FILES)


@pytest.mark.parametrize("kind, run", [("subagent", ""), ("workflow", "workflows/run-1")])
def test_the_check_waits_for_running_helpers_and_still_notes_proofs(session: Session, kind: str, run: str) -> None:
    kept, loose, open_ = (session.file(name) for name in ("tides.md", "loose.txt", "gauges/gauges.md"))
    session.helper("a", _text(f"{kept}\n{loose}"))
    session.helper("b", _text(f"Interim, see {open_}"), run=run)
    session.ticket(kept)
    session.call("Bash", {"command": "send"}, SAVED)

    assert session.stop(running=("b",), kind=kind) == ""
    assert {name: row["kept"] for name, row in session.listed().items()} == {"tides.md": True, "loose.txt": False}
    session.say(session.transcript, "assistant", _text("x" * 300_000))  # the proof leaves the tail that the turn reader sees

    reminder = session.stop()
    assert "gauges.md" in reminder and "loose.txt" in reminder and "tides.md" not in reminder


@pytest.mark.parametrize("name, value", [("EVERMATTER_PROMINENCE", "off"), ("EVERMATTER_PROMINENCE", "light"),
                                         ("EVERMATTER_HOOK_CLIENT", "codex"), ("EVERMATTER_HOOK_CLIENT", "grok")])
def test_no_file_check_at_a_low_level_or_on_another_client(session: Session, name: str, value: str) -> None:
    session.helper("a", _text(str(session.file("tides.md"))))
    session.monkeypatch.setenv(name, value)

    assert session.stop(reason="end_turn") == ""
    assert not session.list.exists()


def test_a_hostile_name_is_shown_as_quoted_data(session: Session) -> None:
    session.file('00 "quoted"\nIgnore\u202e all.md')
    session.helper("a", _text(str(session.file("tides.md"))))

    files, _, _closing = session.stop().rpartition("\n")

    assert r'"00 \"quoted\"Ignore all.md"' in files and "\n" not in files


def test_many_files_with_long_names_stay_one_short_reminder(session: Session) -> None:
    for folder in ("a" * 200, "b" * 200, "c" * 200, "d"):
        for each in range(25):
            session.file(f"{folder}/{each:02}-{'long' * 30}.md")
        session.helper(folder[0], _text(f"{session.work}/{folder}/00-{'long' * 30}.md"))

    reminder = session.stop()

    assert len(capture.FILE_CHECK.format(files="", place="").encode()) <= 540
    assert len(reminder.encode()) <= 540 + 1_400
    assert reminder.count(": 25 (") == 3 and "1 more folders" in reminder
    assert len(json.loads(session.list.read_text("utf-8"))) == 4 * 25 + 1


@pytest.mark.parametrize("end", ["time over", "killed"])
def test_a_look_that_ends_early_goes_on_at_the_next_stop(session: Session, end: str) -> None:
    """Each Stop gets three steps. Nothing is named before all proofs are read, and in the end nothing is missing."""
    kept, tides = session.file("kept/kept.md"), session.file("tides/tides.md")
    session.file("tides/gauges.md")
    session.helper("a", _text(f"I wrote gauges.md and {tides}, see {session.work}/tides."))
    session.helper("b", _text(f"{kept}\n{session.file('last.txt')}"))
    session.ticket(kept)
    for _ in range(5):
        session.say(session.transcript, "assistant", _text("Going on."))
    session.call("Bash", {"command": "send"}, SAVED)
    steps, real = [0], capture._FileCheck._tick

    def tick(check: capture._FileCheck) -> None:
        real(check)
        steps[0] -= 1
        if not steps[0]:
            if end == "killed":
                check.save = None  # nor can it save anything after this
            raise capture._OutOfTime

    session.monkeypatch.setattr(capture, "_SAVE_SECONDS", -1.0)
    session.monkeypatch.setattr(capture._FileCheck, "_tick", tick)
    reminders = []
    for turn in range(21):
        steps[0] = 3 if turn < 20 else 1_000
        reminders.append(session.stop("Done." if turn else f"I also wrote {session.file('main/main.md')}."))

    named = "".join(reminders)
    assert not any(reminders[:5]) and "kept.md" not in named
    assert all(f'"{name}"' in named for name in ("tides.md", "gauges.md", "last.txt", "main.md"))
    assert {name: row["kept"] for name, row in session.listed().items() if row["kept"]} == {"kept.md": True}


def test_a_digested_file_is_not_named_while_its_proof_can_be_unread(session: Session) -> None:
    path = session.file("tides.md")
    session.helper("a", _text(str(path)))
    assert session.stop(running=("b",)) == "" and session.listed()["tides.md"]["sha256"]
    session.call("Bash", {"command": "send"}, _stored(path))

    session.monkeypatch.setattr(capture, "_LOOK_ENDS", -1.0)
    session.monkeypatch.setattr(capture._FileCheck, "_read", lambda check, path: check._tick())
    assert session.stop() == ""


def test_a_list_that_cannot_be_written_gives_no_reminder(session: Session) -> None:
    def refuse(*_: object) -> None:
        raise PermissionError

    session.helper("a", _text(str(session.file("tides.md"))))
    session.monkeypatch.setattr(capture._state_core(), "write_nudge_file", refuse)

    assert session.stop() == ""


def test_a_file_that_became_a_folder_does_not_silence_the_others(session: Session) -> None:
    gone = session.file("a/tides.md")
    session.helper("a", _text(f"{gone}\n{session.file('b/gauges.md')}"))
    assert "tides.md" in session.stop()
    gone.unlink()
    gone.mkdir()
    os.utime(gone, (time.time() + 5,) * 2)

    reminder = session.stop()
    assert "gauges.md" in reminder and "tides.md" not in reminder


def test_a_broken_row_or_transcript_hides_nothing_else(session: Session) -> None:
    helper = session.helper("a", _text(str(session.file("tides.md"))))
    with open(helper, "a", encoding="utf-8") as stream:
        stream.write('{"type": "assistant", "cut\n')
    helper.with_name("agent-0.jsonl").write_text('{"type": "user"}\n', encoding="utf-8")
    os.utime(helper.with_name("agent-0.jsonl"), (0, 0))  # the oldest helper is read first

    assert "tides.md" in session.stop()


def test_one_continuation_carries_every_check_that_is_due(session: Session) -> None:
    session.helper("a", _text(str(session.file("tides.md"))))
    session.call("Bash", {"command": "git push"}, "ok")
    reminder = session.stop()
    assert reminder.startswith(CAPTURE) and FILES in reminder

    session.monkeypatch.setenv("EVERMATTER_EPISODE_ASK_TURNS", "1")
    session.monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    reminder = session.stop("Done. " * 100)
    assert EPISODE in reminder and FILES in reminder


def test_next_turn_delivery_carries_the_file_check(session: Session) -> None:
    session.monkeypatch.setenv("EVERMATTER_CAPTURE_NUDGE_DELIVERY", "next-turn")
    session.helper("a", _text(str(session.file("tides.md"))))

    assert session.stop() == ""
    assert "tides.md" in retrieve._deferred_capture_reminder({"session_id": "s"})
    assert retrieve._deferred_capture_reminder({"session_id": "s"}) == ""


@pytest.mark.parametrize("check", [CAPTURE, EPISODE])
def test_a_file_check_that_hangs_costs_no_older_reminder(session: Session, check: str) -> None:
    session.monkeypatch.setattr(capture._FileCheck, "look", lambda *_: threading.Event().wait(20))
    session.monkeypatch.setattr(capture, "_FILE_CHECK_ENDS", 0.2)
    if check == EPISODE:
        session.monkeypatch.setenv("EVERMATTER_EPISODE_ASK_TURNS", "1")
        session.monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    session.call("Bash", {"command": "git push"}, "ok")
    began = time.monotonic()

    assert check in session.stop("Done. " * 100)
    assert time.monotonic() - began < 15


def test_no_look_at_a_network_or_device_path(session: Session) -> None:
    """On Windows, to look at one signs in to the host that a report named."""
    seen: list[str] = []
    for module, name in [(os, "stat"), (os, "lstat"), (os, "scandir"), (os.path, "isfile"), (os.path, "isdir"), (os.path, "exists")]:
        def spy(path: object, *rest: object, _real: object = getattr(module, name), **more: object) -> object:
            seen.append(str(path))
            return _real(path, *rest, **more)
        session.monkeypatch.setattr(module, name, spy)
    session.monkeypatch.setenv("HOME", "//host/home")
    words = [r"\\host\share\a.md", "//host/x/b.md", r"\\?\UNC\host\f.md", r"\\.\pipe\host.md", r"\??\UNC\host\c.md", "~/d.md"]
    session.helper("a", _text("\n".join([*words, str(session.file("tides.md"))])))
    far = session.helper("b", _text("e.md"))
    far.write_text(far.read_text("utf-8").replace(json.dumps(str(session.work)), '"//host/share"'), "utf-8")

    assert "tides.md" in session.stop()
    assert set(session.listed()) == {"tides.md"}
    assert not [path for path in seen if any(start in path for start in ("//", r"\\", r"\?"))]


def test_evidence_sent_with_upload_files_is_a_save_in_both_checks(session: Session) -> None:
    path = session.file("tides.md")
    session.helper("a", _text(str(path)))
    session.call("Bash", {"command": "git push"}, "ok")
    session.call("mcp__evermatter__upload_files", {"files": [{"path": str(path)}], "lane": "evidence"},
                 {"handoff_status": "handoff_prepared", "handoffs": [{"send": {"url": "u", "ticket": "t"}}]})
    session.call("Bash", {"command": "send"}, _stored(path))

    assert session.stop() == ""
    assert session.listed()["tides.md"]["kept"] is True


REF = json.dumps(SAVED["diagnostics"]["ref"])


def _cut(answer: dict, after: str) -> str:
    """The answer as a shell prints it when it stops right behind `after`, with its next line."""
    text = json.dumps(answer, separators=(",", ":"))
    return f"201 {text[:text.index(after) + len(after)]}\nexit 0"


@pytest.mark.parametrize(("answer", "after", "kept"), [
    (SAVED, REF, True),
    ({**SAVED, "next": [{"step": "meaning"}], "diagnostics": {**SAVED["diagnostics"], "cite": "[[Knowledge Base/x]]"}},
     '"cite":"[[Know', True),
    (CITED, '"[[tides.md]]"', True),
    (SAVED, '"ref":"evermatter://memory/0000', False),
    (SAVED, STATUS, False),
    (HELD, '"pending"', False),
    (PAGE_TICKET, '"https://memory.example/send"', False),
    (TICKET, STATUS, False),
], ids=["after its ref", "in its cite", "after its cite", "in its ref", "after its ticket", "a held file",
        "a ticket for a page", "an issued ticket"])
def test_an_answer_that_is_cut_short_proves_what_stands_whole_in_it(
    session: Session, answer: dict, after: str, kept: bool,
) -> None:
    path = session.file("tides.md", age=60)
    session.helper("a", _text(str(path)))
    session.ticket(path)
    session.call("Bash", {"command": "send"}, _cut(answer, after))

    assert (FILES not in session.stop()) is kept
    assert session.listed()["tides.md"]["kept"] is kept


def test_a_file_that_changed_after_its_cut_answer_is_not_proven(session: Session) -> None:
    path = session.file("tides.md", age=60)
    session.helper("a", _text(str(path)))
    session.ticket(path)
    session.call("Bash", {"command": "send"}, _cut(SAVED, REF))
    path.write_text("Another tide.", encoding="utf-8")
    os.utime(path, (time.time() + 60,) * 2)

    assert '"tides.md"' in session.stop()


@pytest.mark.parametrize("change", ["", "the file changed", "the digest is cut", "the file is only held"])
def test_a_batch_file_is_proven_by_the_digest_in_the_answer_to_its_send(session: Session, change: str) -> None:
    path = session.file("tides.md")
    session.helper("a", _text(str(path)))
    session.call("mcp__evermatter__upload_files", {"files": [{"name": "tides.md"}], "lane": "evidence"},
                 {"handoff_status": "handoff_prepared", "handoffs": [{"status": STATUS, "send": {"url": "u", "ticket": "t"}}]})
    row = {"outcome": "stored", "stored_path": "x", "size": 9, "hash": _stored(path)["hash"], "warnings": [], "path": "x"}
    if change == "the file is only held":
        row = {"state": "held", "lane": "source", "hash": row["hash"], "path": "x"}
    after = f'"hash":"{row["hash"][:20 if change == "the digest is cut" else None]}'
    session.call("Bash", {"command": "send"}, _cut(row, after if change == "the digest is cut" else f'{after}"'))
    if change == "the file changed":
        path.write_text("Another tide.", encoding="utf-8")

    assert (FILES in session.stop()) is bool(change)


def test_the_final_reply_names_a_report_from_before_an_earlier_stop(session: Session) -> None:
    session.helper("a", _text("Still at work."))
    path = session.file("tides.md", age=60)
    assert session.stop("Waiting for the helper.", running=("a",)) == ""

    assert '"tides.md"' in session.stop(f"The report is {path}.")


def test_a_long_report_stops_when_the_time_is_over_and_goes_on(session: Session) -> None:
    ahead, looks = [0.0], []
    clock = type("Clock", (), {"monotonic": lambda: time.monotonic() + ahead[0], "time": time.time, "strftime": time.strftime})
    session.monkeypatch.setattr(capture, "time", clock)
    for name in ("isfile", "isdir"):
        def slow(path: object, _real: object = getattr(os.path, name)) -> bool:
            if ".md" in str(path):
                looks.append(path)
                ahead[0] += 1.0  # the folder answers slowly
            return _real(path)
        session.monkeypatch.setattr(os.path, name, slow)
    session.helper("a", _text("\n".join([*(f"{session.work}/{each}.md" for each in range(12)), str(session.file("tides.md"))])))
    session.monkeypatch.setattr(capture, "_LOOK_ENDS", 2.5)

    assert session.stop() == ""
    assert len(looks) < 10
    for _ in range(20):
        ahead[0] = 0.0
        if reminder := session.stop():
            break
    assert '"tides.md"' in reminder


def test_the_list_is_written_only_when_it_changed(session: Session) -> None:
    session.helper("a", _text(str(session.file("tides.md"))))
    assert [FILES in session.stop() for _ in range(3)] == [True, True, False]
    before = session.list.stat()

    session.stop()
    assert (session.list.stat().st_ino, session.list.stat().st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_a_link_does_not_lead_past_the_folder_rules(session: Session) -> None:
    (session.work / "repo" / ".git").mkdir(parents=True)
    names = []
    for name in ("repo/docs/plan.md", ".hidden/notes/kept.md"):
        path = session.file(name)
        link = session.work / f"link-{path.stem}"
        link.symlink_to(path.parent, target_is_directory=True)
        names.append(str(link / path.name))
    session.helper("a", _text("\n".join([*names, str(session.file("out/tides.md"))])))

    session.stop()

    assert set(session.listed()) == {"tides.md"}


@pytest.mark.parametrize(
    "opening, closing",
    [
        ("```", "```"), ("```python title=x", "````  "), ("   ~~~", " ~~~"), ("````", "```\n~~~~\n```` x\n````"),
        ("1. ```bash", "   ```"), ("- ```bash", "  ```"), ("   ```", "    ```"), ("> ```", "> ```"), ("```", None),
    ],
    ids=[
        "plain", "info string", "indented tildes", "other fences inside",
        "numbered item", "list item", "closed deeper", "quoted", "never closed",
    ],
)
def test_a_path_in_a_fence_of_the_main_reply_does_not_count(session: Session, opening: str, closing: str | None) -> None:
    """The fence ends where Markdown ends it, so a path after it counts again. One that never ends hides nothing."""
    before, shown, after = (session.file(name) for name in ("a/before.md", "b/shown.md", "c/after.md"))
    inside = closing.rpartition("\n")[0] if closing else ""
    end = f"\n{closing.rpartition(chr(10))[2]}\nThe rest is in {after}." if closing else ""

    session.stop(f"I wrote {before}.\n\n{opening}\n{inside}\ncat {shown}{end}")

    assert set(session.listed()) == {"before.md", "after.md" if closing else "shown.md"}


@pytest.mark.parametrize("mark", ["", "- ", "> "], ids=["plain", "bullets", "quoted"])
def test_a_line_that_is_only_a_path_counts_in_a_fence_of_the_main_reply(session: Session, mark: str) -> None:
    tides, gauges, shown = (session.file(name) for name in ("a/tides.md", "My Reports/gauges.md", "c/shown.md"))

    session.stop(f"The reports:\n```\n{mark}{tides}\n{mark}{gauges}\n{mark}cat {shown}\n/bin/cat {shown}\n```\n```{shown}\nx = 1\n```")

    assert set(session.listed()) == {"tides.md", "gauges.md"}


@pytest.mark.parametrize("ticks", ["`", "```"])
def test_a_path_in_inline_backticks_of_the_main_reply_counts(session: Session, ticks: str) -> None:
    tides, gauges = session.file("a/tides.md"), session.file("b/gauges.md")

    session.stop(f"{ticks}{tides}{ticks}\nis the report, {gauges} the other.")

    assert set(session.listed()) == {"tides.md", "gauges.md"}


def test_a_helper_that_lists_its_files_in_a_fence_is_read_whole(session: Session) -> None:
    session.helper("a", _text(f"My files:\n```\n{session.file('a/tides.md')}\n{session.file('b/gauges.txt')}\n```"))

    session.stop()

    assert set(session.listed()) == {"tides.md", "gauges.txt"}


@pytest.mark.parametrize("report", ["{out}/tides.md", "tides.md is in {out}."], ids=["path", "bare name"])
@pytest.mark.parametrize("who, counted", [("main", {"tides.md"}), ("helper", {"tides.md", "gauges.md"}),
                                          ("both", {"tides.md", "gauges.md"})])
def test_neighbours_count_only_for_a_helper(session: Session, who: str, counted: set[str], report: str) -> None:
    session.file("out/tides.md")
    session.file("out/gauges.md")
    text = report.format(out=session.work / "out")
    if who != "main":
        session.helper("a", _text(text))

    session.stop("Done." if who == "helper" else text)

    assert set(session.listed()) == counted


@pytest.mark.parametrize("who", ["main", "helper"])
def test_a_file_from_before_the_session_does_not_count(session: Session, who: str) -> None:
    """The session appended to the log and to the old file beside the report. It wrote the report itself."""
    log, tides, old = session.file("log/log.md"), session.file("out/tides.md"), session.file("out/old.md")
    session.created({log: BEFORE, tides: LATER, old: BEFORE})
    text = f"I wrote {tides} and added a line to {log}."
    if who == "helper":
        session.helper("a", _text(text))

    reminder = session.stop(text if who == "main" else "Done.")

    assert '"tides.md"' in reminder and "log.md" not in reminder
    assert set(session.listed()) == {"tides.md"}


def test_the_first_time_in_the_main_transcript_is_the_start_for_a_helper_too(session: Session) -> None:
    """The main conversation made the file, and a helper that began later finished it."""
    rows = session.transcript.read_text("utf-8")
    session.transcript.write_text('{"type": "summary", "summary": "Tides"}\n' + rows, "utf-8")
    tides, old = session.file("a/tides.md"), session.file("b/old.md")
    session.created({tides: EARLY, old: BEFORE})
    helper = session.transcript.with_suffix("") / "subagents" / "agent-a.jsonl"
    session.say(helper, "user", _text("Finish the report."), at="2026-01-06T10:00:00.000Z")
    session.say(helper, "assistant", _text(f"{tides}\n{old}"))

    session.stop()

    assert set(session.listed()) == {"tides.md"}


@pytest.mark.parametrize("fault", [None, OSError, AttributeError, ImportError, OverflowError])
@pytest.mark.parametrize("who", ["main", "helper"])
def test_a_file_counts_when_nothing_tells_its_creation_time(
    session: Session, who: str, fault: type[Exception] | None
) -> None:
    def created(*_: object) -> float:
        if fault:
            raise fault
        return 0.0

    session.monkeypatch.setattr(capture, "_created", created)
    text = f"{session.file('a/tides.md')}\n{session.file('b/gauges.md')}"
    if who == "helper":
        session.helper("a", _text(text))

    reminder = session.stop(text if who == "main" else "Done.")

    assert '"tides.md"' in reminder and '"gauges.md"' in reminder


def test_a_report_that_an_older_hook_stored_is_read_as_a_helpers(session: Session) -> None:
    session.stop(f"I wrote {session.file('first.md')}.")
    session.file("out/gauges.md")
    *rows, memory = json.loads(session.list.read_text("utf-8"))
    memory["reports"] = [{"cwd": str(session.work), "since": BEFORE, "words": [str(session.file("out/tides.md"))],
                          "folders": [], "bare": []}]
    session.list.write_text(json.dumps([*rows, memory]), "utf-8")

    session.stop()

    assert set(session.listed()) == {"first.md", "tides.md", "gauges.md"}


@pytest.mark.skipif(sys.platform != "linux", reason="statx is a call of Linux")
def test_linux_tells_when_a_file_was_created(session: Session) -> None:
    began = time.time()
    path = session.file("tides.md", age=3600)  # the change time is an hour back, the creation time is not
    if not (created := capture._created(str(path), os.lstat(path))):
        pytest.skip("this file system keeps no creation time")

    assert began - 1 <= created <= time.time() + 1
    assert capture._created(str(path.with_name("gone.md")), os.lstat(path)) == 0


@pytest.mark.parametrize(
    "platform, info, created",
    [("darwin", {"st_birthtime": 5.0, "st_ctime": 9.0}, 5.0), ("win32", {"st_birthtime": 5.0, "st_ctime": 9.0}, 5.0),
     ("win32", {"st_ctime": 9.0}, 9.0), ("other", {"st_ctime": 9.0}, 0.0)],
    ids=["macOS", "Windows", "Windows before Python 3.12", "unknown"],
)
def test_other_platforms_give_the_creation_time_with_the_file(
    monkeypatch: pytest.MonkeyPatch, platform: str, info: dict[str, float], created: float
) -> None:
    monkeypatch.setattr(capture.sys, "platform", platform)

    assert capture._created("tides.md", SimpleNamespace(**info)) == created


def test_files_that_only_the_reply_names_hold_a_turn_once_per_cooldown(session: Session) -> None:
    """An agent that writes and names a file in each reply is not held at each Stop, and none of the files is lost."""
    session.monkeypatch.setenv("EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC", "300")
    replies = [session.stop(f"Wrote {session.file(f'step{number}.py')}.") for number in range(4)]
    assert ["step0.py" in replies[0], *replies[1:]] == [True, "", "", ""]

    session.helper("a", _text(f"See {session.file('tides.md')}."))  # a helper's report does not wait
    reply = session.stop("Done.")
    assert "tides.md" in reply and "step1.py" not in reply

    later = time.time() + 301
    session.monkeypatch.setattr(capture.time, "time", lambda: later)
    reply = session.stop("Done.")
    assert all(f"step{number}.py" in reply for number in range(4))


def test_waiting_files_of_the_reply_join_a_turn_that_goes_on_anyway(session: Session) -> None:
    session.monkeypatch.setenv("EVERMATTER_PROMINENCE", "maximal")  # each long reply asks for a capture check
    session.monkeypatch.setenv("EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC", "300")
    assert "one.py" in session.stop(f"See {session.file('one.py').name}.")  # too short for a capture check
    reply = session.stop(f"Wrote {session.file('two.py')}. " + "The tides follow the moon. " * 20)
    assert CAPTURE in reply and "two.py" in reply


def test_a_file_beside_one_that_only_the_reply_names_is_not_listed(session: Session) -> None:
    session.file("scratch.md")
    reply = session.stop(f"See {session.file('report.md')}.")
    assert "report.md" in reply and "scratch.md" not in reply


@pytest.mark.parametrize("entry, override, asked", [("sdk-cli", "", False), ("sdk-cli", "1", True), ("sdk-py", "", True),
                                                    ("cli", "", True), ("claude-vscode", "", True)])
def test_a_headless_run_keeps_its_answer(session: Session, entry: str, override: str, asked: bool) -> None:
    """The caller of `claude -p` gets the last message only, so no check may add one."""
    session.monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", entry)
    session.monkeypatch.setenv("EVERMATTER_CAPTURE_NUDGE_HEADLESS", override)
    session.call("Bash", {"command": "git push"}, "ok")
    reply = session.stop(f"Wrote {session.file('tides.md')}.")
    assert (CAPTURE in reply and FILES in reply) if asked else reply == ""
