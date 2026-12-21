"""The Antigravity and Grok Build editions' hooks, run on payloads built from each client's documented fields.

Antigravity's `PostToolUse` carries `toolCall`, a string `result`, an optional `error` and
`rootConversationId`; its `Stop` carries `conversationId`, `rootConversationId`, `terminationReason`,
`fullyIdle` and `continuationActive`, and no reply text. Grok Build's hooks carry camelCase keys
(`sessionId`, `toolName`, `toolResult`; on Stop `reason`, `stopHookActive`, `lastAssistantMessage`). The
shapes a real client sends are checked in the real-client proof, which belongs to the release gate.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evermatter import episode_capture
from evermatter._hooks import evermatter_capture_nudge as hook
from evermatter._hooks import evermatter_continuation_checkpoint as core
from evermatter._hooks import evermatter_retrieve_nudge as retrieve_hook
from evermatter._hooks import evermatter_tool_result as tool_result_hook

HOOKS = Path(__file__).resolve().parents[1] / "src" / "evermatter" / "_hooks"
ROOT = "root-conversation"
SUBAGENT = "subagent-conversation"
GROK_SESSION = "grok-session"
SUBSTANTIVE = "We compared the two lamps and settled the finish. " + "x" * 400
AGY_TOOL = "mcp_evermatter_evermatter_{}"
GROK_TOOL = "evermatter__{}"
SAVED = json.dumps({"success": True, "data": {"saved_to_vault": True}})


@pytest.fixture
def maximal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, float]:
    """The `maximal` level, a state home in `tmp_path` and a clock that each turn below moves past the cooldown."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "maximal")
    monkeypatch.setenv("EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC", "0")
    for name in (
        "EVERMATTER_CAPTURE_NUDGE_DISABLE",
        "EVERMATTER_CAPTURE_NUDGE_MIN_CHARS",
        "EVERMATTER_CAPTURE_NUDGE_DELIVERY",
        "EVERMATTER_EPISODE_ASK_TURNS",
        "EVERMATTER_EPISODE_ASK_COOLDOWN_SEC",
    ):
        monkeypatch.delenv(name, raising=False)
    clock = {"now": 1_000_000.0}
    monkeypatch.setattr(hook.time, "time", lambda: clock["now"])
    return clock


def _run(
    module,  # noqa: ANN001
    client: str,
    event: dict,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *flags: str,
) -> str:
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", client)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    assert module.main(["--client", client, *flags]) == 0
    return capsys.readouterr().out.strip()


# ---- Antigravity ----


def _agy_tool(name: str, result: str, *, conversation: str = ROOT, error: str | None = None, args=None) -> dict:  # noqa: ANN001
    event = {
        "hookEventName": "PostToolUse",
        "conversationId": conversation,
        "rootConversationId": ROOT,
        "toolCall": {"id": "call-1", "name": AGY_TOOL.format(name), "args": args or {}},
        "stepIdx": 4,
        "result": result,
    }
    if error is not None:
        event["error"] = error
    return event


def _agy_stop(
    *,
    conversation: str = ROOT,
    reason: str = "NO_TOOL_CALL",
    idle: bool = True,
    continuation: bool = False,
    root: str | None = ROOT,
) -> dict:
    event = {
        "hookEventName": "Stop",
        "conversationId": conversation,
        "executionNum": 1,
        "terminationReason": reason,
        "fullyIdle": idle,
        "continuationActive": continuation,
    }
    if root is not None:
        event["rootConversationId"] = root
    return event


class Agy:
    """One Antigravity session's hooks, run in-process."""

    def __init__(self, clock: dict[str, float], monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # noqa: ANN001
        self.clock, self.monkeypatch, self.capsys = clock, monkeypatch, capsys

    def tool(self, *args, **kwargs) -> str:  # noqa: ANN002, ANN003
        return _run(tool_result_hook, "antigravity", _agy_tool(*args, **kwargs), self.monkeypatch, self.capsys)

    def stop(self, **kwargs) -> dict:  # noqa: ANN003
        out = _run(hook, "antigravity", _agy_stop(**kwargs), self.monkeypatch, self.capsys)
        self.clock["now"] += 1000
        return json.loads(out)  # Antigravity needs JSON on every Stop reply: `{}` allows the stop


@pytest.fixture
def agy(maximal: dict[str, float], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Agy:
    return Agy(maximal, monkeypatch, capsys)


def _is_episode_ask(reply: dict | None) -> bool:
    return bool(reply) and reply.get("reason", "").startswith("[Evermatter episode check]")


def _k() -> int:
    return hook._EPISODE_ASK_PRESETS["maximal"][0]


def test_every_antigravity_reply_is_json_even_when_the_hook_adds_nothing(agy: Agy) -> None:
    assert json.loads(agy.tool("list_review_items", "{}")) == {}
    assert agy.stop() == {}
    assert agy.stop(conversation=SUBAGENT) == {}


def test_a_root_stop_that_ends_a_turn_counts_it_and_the_kth_asks_for_an_episode(agy: Agy) -> None:
    replies = [agy.stop() for _ in range(_k())]

    assert replies[:-1] == [{}] * (_k() - 1)
    ask = replies[-1]
    assert _is_episode_ask(ask)
    assert ask["decision"] == "continue"  # Antigravity continues on `continue`; `block` is not its word
    assert episode_capture.hook_key("antigravity", ROOT) in ask["reason"]


@pytest.mark.parametrize(
    "stop",
    [
        {"reason": "USER_CANCELED"},
        {"reason": "ERROR"},
        {"reason": "MAX_INVOCATIONS"},
        {"reason": "NO_TOOL_CALL", "idle": False},
        {"conversation": SUBAGENT},
        {"root": None},  # CLI before 1.5.22 and App before 2.38 send no root conversation
    ],
    ids=["cancelled", "error", "limit", "not idle", "subagent", "no root id"],
)
def test_a_stop_that_does_not_end_the_root_turn_records_nothing_and_asks_nothing(agy: Agy, stop: dict) -> None:
    # k-1 real turns, then k stops that must not count: the k-th real turn is still the first to ask.
    replies = [agy.stop() for _ in range(_k() - 1)]
    assert [agy.stop(**stop) for _ in range(_k())] == [{}] * _k()
    replies.append(agy.stop())

    assert not any(_is_episode_ask(reply) for reply in replies[:-1])
    assert _is_episode_ask(replies[-1])


def test_a_subagent_save_counts_for_the_root_and_its_own_stop_asks_nothing(agy: Agy, tmp_path: Path) -> None:
    for _ in range(_k() - 1):
        agy.stop()
    agy.tool("save_episode", SAVED, conversation=SUBAGENT, args={"subject": "Harbor lamp purchase"})

    assert agy.stop(conversation=SUBAGENT) == {}  # the subagent's Stop consumed nothing
    # The root's next Stop reads the mark: that turn would have been the k-th and asks for nothing.
    assert agy.stop() == {}
    results = [agy.stop() for _ in range(_k())]
    assert not any(_is_episode_ask(reply) for reply in results[:-1])
    assert _is_episode_ask(results[-1])


def test_a_subagent_write_quiets_nothing_it_never_asked_and_is_marked_under_the_root(
    agy: Agy, tmp_path: Path
) -> None:
    agy.tool("create_note", SAVED, conversation=SUBAGENT, args={"title": "n"})

    assert core.take_nudge_marks(tmp_path / "state", "antigravity", ROOT) == ["write"]
    assert core.take_nudge_marks(tmp_path / "state", "antigravity", SUBAGENT) == []


def test_a_failed_antigravity_tool_call_leaves_no_mark(agy: Agy, tmp_path: Path) -> None:
    agy.tool("create_note", SAVED, error="tool call failed: permission denied")
    agy.tool("create_note", json.dumps({"success": False, "error": {"code": "rejected"}}))

    assert core.take_nudge_marks(tmp_path / "state", "antigravity", ROOT) == []


def test_a_call_without_a_root_conversation_records_no_mark(agy: Agy, tmp_path: Path) -> None:
    event = _agy_tool("create_note", SAVED)
    del event["rootConversationId"]

    _run(tool_result_hook, "antigravity", event, agy.monkeypatch, agy.capsys)

    assert core.take_nudge_marks(tmp_path / "state", "antigravity", ROOT) == []


def test_the_saved_level_in_a_result_string_reaches_the_hooks(agy: Agy, tmp_path: Path) -> None:
    engagement = {"engagement": {"level": "light", "source": "preference", "context": "coding"}}
    agy.monkeypatch.delenv("EVERMATTER_PROMINENCE")

    agy.tool("read_instructions", json.dumps(engagement))

    assert hook._prominence() == "light"
    assert retrieve_hook._prominence() == "light"


def test_a_record_in_a_continuation_resets_the_count_without_asking(agy: Agy) -> None:
    for _ in range(_k() - 1):
        agy.stop()
    agy.tool("save_episode", SAVED, args={"subject": "Harbor lamp purchase"})

    # The agent answered an ask: its continuation Stop notes the record and asks nothing.
    assert agy.stop(continuation=True) == {}
    results = [agy.stop() for _ in range(_k())]
    assert not any(_is_episode_ask(reply) for reply in results[:-1])
    assert _is_episode_ask(results[-1])


def test_at_off_a_stop_asks_nothing_and_still_answers_json(
    agy: Agy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "off")

    assert [agy.stop() for _ in range(_k() + 2)] == [{}] * (_k() + 2)


def test_a_capture_reminder_never_waits_for_a_next_turn_that_no_hook_delivers(
    agy: Agy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_CAPTURE_NUDGE_DELIVERY", "next-turn")
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "antigravity")

    assert hook._delivery() == "stop"


# ---- Grok Build ----


def _grok_tool(name: str, result: str = SAVED, *, args=None) -> dict:  # noqa: ANN001
    return {
        "hookEventName": "PostToolUse",
        "sessionId": GROK_SESSION,
        "cwd": "/work",
        "workspaceRoot": "/work",
        "toolName": GROK_TOOL.format(name),
        "toolInput": args or {},
        "toolResult": result,
    }


def _grok_stop(*, reason: str = "end_turn", active: bool = False, message: str | None = SUBSTANTIVE) -> dict:
    event = {
        "hookEventName": "Stop",
        "sessionId": GROK_SESSION,
        "reason": reason,
        "stopHookActive": active,
    }
    if message is not None:
        event["lastAssistantMessage"] = message
    return event


class Grok:
    def __init__(self, clock: dict[str, float], monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # noqa: ANN001
        self.clock, self.monkeypatch, self.capsys = clock, monkeypatch, capsys

    def tool(self, *args, **kwargs) -> str:  # noqa: ANN002, ANN003
        return _run(tool_result_hook, "grok", _grok_tool(*args, **kwargs), self.monkeypatch, self.capsys)

    def stop(self, **kwargs) -> dict | None:  # noqa: ANN003
        out = _run(hook, "grok", _grok_stop(**kwargs), self.monkeypatch, self.capsys)
        self.clock["now"] += 1000
        return json.loads(out) if out else None


@pytest.fixture
def grok(maximal: dict[str, float], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Grok:
    return Grok(maximal, monkeypatch, capsys)


def _is_capture_reminder(reply: dict | None) -> bool:
    return bool(reply) and reply["reason"].startswith("[Evermatter capture check]")


def test_a_grok_save_is_counted_by_the_stop_hook(
    grok: Grok, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_EPISODE_ASK_TURNS", "50")  # keep the episode ask out of this reminder case
    assert _is_capture_reminder(grok.stop())  # a substantive reply with no save is reminded at `maximal`

    assert grok.tool("create_note", args={"title": "n"}) == ""  # a passive event: nothing for the client to read
    assert core.take_nudge_marks(tmp_path / "state", "grok", GROK_SESSION) == ["write"]
    grok.tool("create_note", args={"title": "n"})

    assert grok.stop() is None  # the write answered this turn's reminder
    assert _is_capture_reminder(grok.stop())  # and answers one Stop only


def test_a_grok_turn_ending_stop_counts_and_the_kth_blocks_with_an_episode_ask(grok: Grok) -> None:
    replies = []
    for _ in range(_k()):
        grok.tool("create_note", args={"title": "n"})  # keeps the per-turn reminder out of the way
        replies.append(grok.stop())

    assert replies[:-1] == [None] * (_k() - 1)
    assert _is_episode_ask(replies[-1])
    assert replies[-1]["decision"] == "block"
    assert episode_capture.hook_key("grok", GROK_SESSION) in replies[-1]["reason"]


@pytest.mark.parametrize("reason", ["cancelled", "error", "session_end"])
def test_a_grok_stop_that_is_not_a_finished_turn_gets_nothing(grok: Grok, reason: str) -> None:
    for _ in range(_k() - 1):
        grok.tool("create_note", args={"title": "n"})
        grok.stop()
    grok.tool("create_note", args={"title": "n"})

    assert grok.stop(reason=reason) is None  # no ask, and the write mark is still waiting
    assert _is_episode_ask(grok.stop())  # so the next finished turn is the k-th


def test_a_grok_continuation_stop_asks_nothing_and_a_record_there_resets_the_count(grok: Grok) -> None:
    for _ in range(_k() - 1):
        grok.tool("create_note", args={"title": "n"})
        grok.stop()
    grok.tool("save_episode", args={"subject": "Harbor lamp purchase"})

    assert grok.stop(active=True) is None
    replies = []
    for _ in range(_k()):
        grok.tool("create_note", args={"title": "n"})
        replies.append(grok.stop())
    assert not any(_is_episode_ask(reply) for reply in replies[:-1])
    assert _is_episode_ask(replies[-1])


def test_a_short_grok_reply_is_not_a_counted_turn(grok: Grok) -> None:
    replies = [grok.stop(message="Done.") for _ in range(_k() + 3)]

    assert not any(_is_episode_ask(reply) for reply in replies if reply)


def test_grok_state_lives_in_the_plugin_data_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = tmp_path / "plugin-data"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("GROK_PLUGIN_DATA", str(data))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "maximal")
    monkeypatch.delenv("EVERMATTER_HOOK_HOME", raising=False)
    event = json.dumps(_grok_tool("create_note", args={"title": "n"}))

    done = subprocess.run(
        [
            sys.executable,
            str(HOOKS / "evermatter_tool_result.py"),
            "--client",
            "grok",
            "--hook-home-env",
            "GROK_PLUGIN_DATA",
        ],
        input=event,
        capture_output=True,
        text=True,
        env=dict(os.environ),
        timeout=60,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert core.take_nudge_marks(data, "grok", GROK_SESSION) == ["write"]


# ---- State homes ----


@pytest.mark.parametrize(
    ("client", "expected"),
    [("antigravity", ".gemini/evermatter-hooks"), ("grok", ".grok/evermatter-hooks")],
)
def test_a_client_without_a_data_directory_keeps_state_under_the_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, client: str, expected: str
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.delenv("EVERMATTER_HOOK_HOME", raising=False)
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", client)

    assert core.resolve_home(client) == tmp_path / expected
    assert hook._hook_home() == tmp_path / expected
    assert retrieve_hook._hook_home() == tmp_path / expected
