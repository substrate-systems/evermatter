"""The hook names the repositories a session worked in, and shows a repository's goals when a tool call enters it.

A session works through shell commands: it `cd`s into another worktree, and its lanes work in others. The
hook reads where from each client's own transcript record format (never from command text), sends the
repository keys as `repositories`, and in native activation shows the new repository's goals in the result
of the tool call that entered it. Transcripts here are shaped from real Claude Code and Codex records, and
the repositories are invented. Every transport seam is the credential module's own opener, patched.
"""

from __future__ import annotations

import io
import json
import urllib.error
from pathlib import Path

import pytest
from hook_requests import answer_requests
from test_native_session_context import SESSION, _native_mode, _Response  # noqa: F401 - the autouse fixture
from test_retrieve_nudge_working_set import _clone

from evermatter._hooks import evermatter_retrieve_nudge as hook

ATLAS_REMOTE = "git@github.com:acme/atlas.git"
BEACON_REMOTE = "https://github.com/acme/beacon"
CINDER_REMOTE = "git@github.com:acme/cinder.git"
GOAL = "Every depot schedule works offline."


def _profiles(domain: str, *, state: str = "ready") -> dict:
    """The block the service sends for a repository's profile: its lines, or `unchanged` for a profile the session holds."""
    entry = {"domain": domain, "label": domain.title(), "state": state}
    entry["lines"] = [{"ref": f"{domain}.md#one", "text": GOAL}] if state == "ready" else []
    return {"state": "ready", "about": "The person's standing goals.", "profiles": [entry]}


class _Service:
    """A recall service: it keeps each request body and answers `packet`, or 400 to a body naming a field in `refuses`."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, packet: dict, refuses: tuple[str, ...] = ()) -> None:
        self.bodies: list[dict] = []
        self.packet = packet
        self.refuses = refuses
        answer_requests(monkeypatch, self._answer)

    def _answer(self, request, timeout=None):
        body = json.loads(request.data.decode("utf-8"))
        self.bodies.append(body)
        if any(field in body for field in self.refuses):
            raise urllib.error.HTTPError(request.full_url, 400, "UNKNOWN_PARAM", {}, None)
        return _Response(json.dumps({"success": True, "data": self.packet}).encode("utf-8"))


def _packet(profiles: dict | None = None, token: str = "token-1") -> dict:
    return {
        "map": {"ref": "exomem://map", "generation": "map-1", "description": "Index.", "items": []},
        "domain_profiles": profiles or _profiles("depot"),
        "continuity": token,
        "abstained": False,
    }


def _repositories(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Three invented checkouts: two worktrees of different repositories, and one with no `origin`."""
    atlas = _clone(tmp_path / "atlas", ATLAS_REMOTE)
    beacon = _clone(tmp_path / "beacon-wt", BEACON_REMOTE)
    loose = tmp_path / "scratch"
    loose.mkdir()
    return atlas, beacon, loose


def _key(path: Path) -> str:
    key = hook.repository_key_for(str(path))
    assert key
    return key


def _lines(path: Path, records: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    return path


# Claude Code records: every one carries the session's current `cwd`; the tool result after a `cd` carries the new one.
def _typed(cwd: Path, text: str) -> dict:
    return {"type": "user", "cwd": str(cwd), "message": {"role": "user", "content": text}}


def _call(cwd: Path, call_id: str, command: str) -> dict:
    block = {"type": "tool_use", "id": call_id, "name": "Bash", "input": {"command": command}}
    return {"type": "assistant", "cwd": str(cwd), "message": {"role": "assistant", "content": [block]}}


def _result(cwd: Path, call_id: str) -> dict:
    block = {"type": "tool_result", "tool_use_id": call_id, "content": "ok"}
    return {"type": "user", "cwd": str(cwd), "toolUseResult": {"stdout": "ok"}, "message": {"role": "user", "content": [block]}}


def _prompt(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cwd: Path, transcript: Path | str) -> str:
    event = {
        "hook_event_name": "UserPromptSubmit",
        "prompt": "Check the adapter decisions we made about the depot schedule",
        "session_id": SESSION,
        "cwd": str(cwd),
        "transcript_path": str(transcript),
    }
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps(event)))
    assert hook.main() == 0
    output = capsys.readouterr().out
    return json.loads(output)["hookSpecificOutput"]["additionalContext"] if output.strip() else ""


def _tool_call_done(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], cwd: Path, transcript: Path, call_id: str,
    **fields: str,
) -> str:
    """The context the hook adds to the result of tool call `call_id`, which ran in `cwd`."""
    event = {
        "hook_event_name": "PostToolUse",
        "session_id": SESSION,
        "cwd": str(cwd),
        "transcript_path": str(transcript),
        "tool_name": "Bash",
        "tool_input": {"command": "cd ../beacon-wt && git status"},
        "tool_response": {"stdout": "ok"},
        "tool_use_id": call_id,
        **fields,
    }
    monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps(event)))
    assert hook.main(["--repository-switch"]) == 0
    output = capsys.readouterr().out
    return json.loads(output)["hookSpecificOutput"]["additionalContext"] if output.strip() else ""


# --------------------------------------------------------------------------- #
# Which repositories the request names
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mode", ["mcp", "working_set"])
def test_a_cd_into_another_worktree_adds_its_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, mode: str
) -> None:
    """A session that started in one repository and moved on served only the one it stands in, so the goals of the repository it left never came back."""
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", mode)
    atlas, beacon, _ = _repositories(tmp_path)
    transcript = _lines(
        tmp_path / "session.jsonl",
        [_typed(atlas, "Start with the atlas depot"), _call(atlas, "c1", "cd ../beacon-wt"), _result(beacon, "c1")],
    )
    service = _Service(monkeypatch, _packet())

    _prompt(monkeypatch, capsys, beacon, transcript)

    sent = service.bodies[0]
    assert sent["repository"] == _key(beacon)
    assert sent["repositories"] == [_key(beacon), _key(atlas)]
    wire = json.dumps(sent)
    assert "acme" not in wire and str(tmp_path) not in wire, "a remote or a path never leaves the process"


def test_a_lanes_directory_adds_its_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A lane edits a repository the session itself never entered; only its own transcript, beside the session's, shows where."""
    atlas, beacon, _ = _repositories(tmp_path)
    transcript = _lines(tmp_path / "session.jsonl", [_typed(atlas, "Have a lane fix the beacon schedule")])
    _lines(tmp_path / "session" / "subagents" / "agent-a1.jsonl", [_typed(beacon, "Fix the schedule"), _call(beacon, "l1", "make test")])
    service = _Service(monkeypatch, _packet())

    _prompt(monkeypatch, capsys, atlas, transcript)

    assert service.bodies[0]["repositories"] == [_key(atlas), _key(beacon)]


def test_command_text_adds_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A directory that only a command names is not one the session worked in: reading it from text would guess, and the request stays as it was."""
    atlas, beacon, _ = _repositories(tmp_path)
    commands = [f"git -C {beacon} log -3", f"cd {beacon} && git status", "echo 'beacon-wt'"]
    records = [_typed(atlas, "Compare with the beacon"), *(_call(atlas, f"c{n}", c) for n, c in enumerate(commands))]
    named = _lines(tmp_path / "named.jsonl", records)
    service = _Service(monkeypatch, _packet())

    _prompt(monkeypatch, capsys, atlas, named)
    _prompt(monkeypatch, capsys, atlas, tmp_path / "no-transcript.jsonl")

    fields = ("client", "session", "workspace", "repository", "repositories")
    named_sent, bare_sent = ({k: v for k, v in body.items() if k in fields} for body in service.bodies)
    assert "repositories" not in named_sent
    assert named_sent == bare_sent, "the attribution is the one a session with no transcript sends"


@pytest.mark.parametrize("damage", ["missing", "garbage", "directory"])
def test_an_unreadable_tail_sends_the_working_folder_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, damage: str
) -> None:
    """A transcript the hook cannot read must cost the session the other repositories, never the working folder's own goals."""
    atlas, _, _ = _repositories(tmp_path)
    transcript = tmp_path / "session.jsonl"
    if damage == "garbage":
        transcript.write_bytes(b"\x00\xff not json\n{\"cwd\": 4}\n[1, 2]\n")
    elif damage == "directory":
        transcript.mkdir()
    service = _Service(monkeypatch, _packet())

    context = _prompt(monkeypatch, capsys, atlas, transcript)

    assert service.bodies[0]["repository"] == _key(atlas) and "repositories" not in service.bodies[0]
    assert GOAL in context


def test_a_codex_turn_context_directory_adds_its_key(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Codex keeps the directory in the `turn_context` record's payload, not at the record's top level."""
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "codex")
    atlas, beacon, _ = _repositories(tmp_path)
    message = {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "Move the schedule over"}]}
    transcript = _lines(
        tmp_path / "rollout.jsonl",
        [
            {"type": "turn_context", "payload": {"cwd": str(beacon), "model": "m"}},
            {"type": "response_item", "payload": message},
            {"type": "turn_context", "payload": {"cwd": str(atlas), "model": "m"}},
        ],
    )
    service = _Service(monkeypatch, _packet())

    _prompt(monkeypatch, capsys, atlas, transcript)

    assert service.bodies[0]["repositories"] == [_key(atlas), _key(beacon)]


def test_at_most_four_repositories_are_named_newest_first(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The service refuses a fifth, and a request it refuses serves no goals at all."""
    checkouts = [_clone(tmp_path / f"repo-{n}", f"git@github.com:acme/repo-{n}.git") for n in range(6)]
    transcript = _lines(tmp_path / "session.jsonl", [_typed(path, "work") for path in checkouts])
    service = _Service(monkeypatch, _packet())

    _prompt(monkeypatch, capsys, checkouts[-1], transcript)

    assert service.bodies[0]["repositories"] == [_key(path) for path in reversed(checkouts[2:])]


# --------------------------------------------------------------------------- #
# A service that predates `repositories` still serves the working folder's goals
# --------------------------------------------------------------------------- #


def test_an_older_service_keeps_the_working_folders_goals_on_the_native_session_fetch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A plugin can update before its service: the refused request must not cost the goals of the repository the session stands in."""
    atlas, beacon, _ = _repositories(tmp_path)
    transcript = _lines(tmp_path / "session.jsonl", [_typed(beacon, "Start here"), _result(atlas, "c1")])
    service = _Service(monkeypatch, _packet(), refuses=("repositories",))

    context = _prompt(monkeypatch, capsys, atlas, transcript)

    assert "repositories" in service.bodies[0] and "repositories" not in service.bodies[1]
    assert service.bodies[1]["repository"] == _key(atlas)
    assert len(service.bodies) == 2
    assert GOAL in context


def test_an_older_service_keeps_the_working_folders_goals_and_the_conversation_on_the_rest_ladder(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`repositories` is newer than `conversation`: dropping it first must not also cost the older field."""
    atlas, beacon, _ = _repositories(tmp_path)
    service = _Service(monkeypatch, {"abstained": True}, refuses=("repositories",))
    sent = hook.attribution(SESSION, str(atlas), [_key(atlas), _key(beacon)])
    conversation = {"recent": [{"role": "user", "text": "Earlier we moved the schedule"}]}

    packet = hook._fetch_packet_via_rest(
        "continue", hook._local_credentials().Lane("rest", None, "sekret"), "", 1.0, sent,
        base_url="http://127.0.0.1:1", conversation=conversation,
    )

    assert packet == {"abstained": True}
    first, second = service.bodies
    assert "repositories" in first and "repositories" not in second
    assert second["conversation"] == conversation and second["repository"] == _key(atlas)


def test_an_older_cli_keeps_the_working_folders_goals(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The CLI rung says the same through its exit status: an older CLI refuses the unknown flag with status 2."""
    atlas, beacon, _ = _repositories(tmp_path)
    argvs: list[list[str]] = []

    class _Process:
        def __init__(self, code: int) -> None:
            self.returncode = code
            self.stdout = json.dumps({"success": True, "data": {"abstained": True}})

    def run(argv, **_kwargs):
        argvs.append(list(argv))
        return _Process(2 if "--repositories" in argv else 0)

    monkeypatch.setattr(hook.shutil, "which", lambda name: "/usr/bin/evermatter")
    monkeypatch.setattr(hook.subprocess, "run", run)
    sent = hook.attribution(SESSION, str(atlas), [_key(atlas), _key(beacon)])

    packet = hook._fetch_packet_via_cli("continue", "", 1.0, sent)

    assert packet == {"abstained": True}
    first, second = argvs
    assert [first[at + 1] for at, flag in enumerate(first) if flag == "--repositories"] == [_key(atlas), _key(beacon)]
    assert "--repositories" not in second and second[second.index("--repository") + 1] == _key(atlas)
    assert len(argvs) == 2


# --------------------------------------------------------------------------- #
# A tool call that enters another repository
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("result_written", [False, True])
def test_a_tool_call_that_enters_another_repository_shows_its_goals(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, result_written: bool
) -> None:
    """The goals of a repository the work just entered must reach the agent before it edits there, not at the next prompt."""
    atlas, beacon, _ = _repositories(tmp_path)
    # The tool call's own assistant record names the directory it began in, and its `cd` shows in the result record.
    # The client may or may not have written that record when this hook runs, and either order must find the switch.
    records = [_typed(atlas, "Move to the beacon"), _call(atlas, "c1", "cd ../beacon-wt")]
    transcript = _lines(tmp_path / "session.jsonl", records + ([_result(beacon, "c1")] if result_written else []))
    service = _Service(monkeypatch, _packet(_profiles("beacon")))

    context = _tool_call_done(monkeypatch, capsys, beacon, transcript, "c1")

    assert len(service.bodies) == 1
    assert service.bodies[0]["repository"] == _key(beacon) and service.bodies[0]["repositories"][0] == _key(beacon)
    assert GOAL in context and "- profile Beacon" in context
    assert "acme" not in context and str(tmp_path) not in context, "no key, remote or path is shown to the model"
    assert len(context) <= hook.HOOK_CONTEXT_MAX_CHARS


def test_a_run_of_calls_in_one_repository_makes_one_fetch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """One fetch per switch, not per call: every shell call fires this hook, and a fetch each would tax the whole session."""
    atlas, beacon, _ = _repositories(tmp_path)
    records = [_typed(atlas, "Move to the beacon"), _call(atlas, "c1", "cd ../beacon-wt")]
    transcript = _lines(tmp_path / "session.jsonl", records)
    service = _Service(monkeypatch, _packet(_profiles("beacon")))

    _tool_call_done(monkeypatch, capsys, beacon, transcript, "c1")
    for call_id in ("c2", "c3", "c4"):
        records += [_result(beacon, call_id), _call(beacon, call_id, "make test")]
        _lines(transcript, records)
        context = _tool_call_done(monkeypatch, capsys, beacon, transcript, call_id)
        assert GOAL not in context

    assert len(service.bodies) == 1


def test_a_lanes_call_leaves_the_goals_for_the_main_agent(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The continuity token is the session's: goals shown to a lane would count as held, and the agent that writes the
    plan would get `unchanged` in their place."""
    atlas, beacon, _ = _repositories(tmp_path)
    transcript = _lines(tmp_path / "session.jsonl", [_typed(atlas, "Review the beacon"), _call(atlas, "c1", "ls")])
    service = _Service(monkeypatch, _packet(_profiles("beacon")))

    context = _tool_call_done(monkeypatch, capsys, beacon, transcript, "lane-call", agent_id="a1")

    assert GOAL not in context and service.bodies == []


def test_a_return_to_a_held_profile_adds_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The continuity token marks a held profile `unchanged`, so going back repeats nothing and the hook keeps no record of its own."""
    atlas, beacon, _ = _repositories(tmp_path)
    records = [_typed(atlas, "Move to the beacon"), _call(atlas, "c1", "cd ../beacon-wt")]
    transcript = _lines(tmp_path / "session.jsonl", records)
    service = _Service(monkeypatch, _packet(_profiles("beacon"), token="token-7"))
    first = _tool_call_done(monkeypatch, capsys, beacon, transcript, "c1")
    records += [_result(beacon, "c1"), _call(beacon, "c2", "ls"), _result(beacon, "c2"), _call(beacon, "c3", "cd ../atlas")]
    _lines(transcript, records)
    quiet = _tool_call_done(monkeypatch, capsys, beacon, transcript, "c2")  # no switch: what a call adds with no goals to show
    service.packet = {**_packet(_profiles("beacon", state="unchanged"), token="token-7"), "map": {"generation": "map-1", "unchanged": True}}

    back = _tool_call_done(monkeypatch, capsys, atlas, transcript, "c3")

    assert GOAL in first and GOAL not in back
    assert len(service.bodies) == 2
    assert service.bodies[1]["continuity"] == "token-7", "the token the first fetch saved goes with the second"
    assert back == quiet


def test_a_tool_call_without_a_readable_transcript_makes_no_fetch(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A switch is read from the transcript alone: with nothing to compare against, the next prompt serves the goals instead."""
    _, beacon, loose = _repositories(tmp_path)
    service = _Service(monkeypatch, _packet())

    _tool_call_done(monkeypatch, capsys, beacon, tmp_path / "absent.jsonl", "c1")
    _tool_call_done(monkeypatch, capsys, loose, _lines(tmp_path / "t.jsonl", [_typed(beacon, "x"), _call(beacon, "c2", "ls")]), "c2")

    assert service.bodies == [], "a directory with no repository is no repository to enter"


def test_a_tool_call_makes_no_fetch_when_involvement_is_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A person who turned the hook off asked for no automatic context, however the session moves."""
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "off")
    atlas, beacon, _ = _repositories(tmp_path)
    transcript = _lines(tmp_path / "session.jsonl", [_typed(atlas, "Move"), _call(atlas, "c1", "cd ../beacon-wt")])
    service = _Service(monkeypatch, _packet(_profiles("beacon")))

    context = _tool_call_done(monkeypatch, capsys, beacon, transcript, "c1")

    assert service.bodies == [] and GOAL not in context
