"""The Antigravity and Grok Build editions' hooks, run on payloads built from each client's published contract.

Antigravity documents its payloads: `PostToolUse` carries `toolCall`, a string `result`, an optional `error`
and `rootConversationId`; `Stop` carries `conversationId`, `rootConversationId`, `terminationReason`,
`fullyIdle`, `continuationActive` and the common field `lastUserInput`, and no reply text. The cases here come
without a log; `test_antigravity_log_hooks.py` has those with one. Grok Build publishes its source (xai-org/grok-build), and the builders below name the Rust type that each payload
mirrors. No payload here was recorded from a client; the real-client proof is a separate step.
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
from evermatter._hooks import evermatter_antigravity as antigravity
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
OWN_TOOLS = {
    "antigravity": ("--level-tools", "mcp_evermatter_evermatter_"),
    "grok": ("--level-tools", "evermatter__"),
}
SAVED = json.dumps({"success": True, "data": {"saved_to_vault": True}})
REFUSED = json.dumps({"error": {"code": "NOTE_INVALID", "message": "Nothing was saved."}})
TYPED = "Compare the two lamps for me"
#: What a client can put where a prompt goes although no person typed it.
MACHINE_TEXTS = {
    "task notification": "<task-notification>The export finished.</task-notification>",
    "reminder": "<system-reminder>\nBackground task export completed.\n</system-reminder>",
    "nothing": "",
}


def _engagement(level: str, *, context: str = "coding", **preference: object) -> dict:
    """The `engagement` block of a `read_instructions` reply, as the server fills it in each context."""
    source = "preference:context" if context == "coding" else "default"
    return {
        "engagement": {
            "level": level if context == "coding" else "maximal",
            "source": source,
            "context": context,
            "preference": {"stored": None, "contexts": {"coding": level}, "operator_override": None, **preference},
        }
    }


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
    for nudge in (hook, retrieve_hook):
        monkeypatch.setattr(nudge, "_account_level", False)  # `main` sets it for the process; a later test must not see it
    if module is tool_result_hook:
        monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")  # as `--activation-mode mcp` in both editions' commands
    else:
        monkeypatch.delenv("EVERMATTER_RETRIEVE_INJECT", raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(event)))
    if module is tool_result_hook:
        flags = (*OWN_TOOLS[client], *flags)  # as the edition's command
    assert module.main(["--client", client, *flags]) == 0
    return capsys.readouterr().out.strip()


def _state(folder: Path, client: str = "antigravity") -> Path:
    """Where the client's hooks keep their state. Antigravity's have a folder for each connection."""
    return antigravity.connection_home(folder / "state") if client == "antigravity" else folder / "state"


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
    last_input: str | None = TYPED,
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
    if last_input is not None:
        event["lastUserInput"] = last_input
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


@pytest.mark.parametrize("text", [*MACHINE_TEXTS.values(), None], ids=[*MACHINE_TEXTS, "no field"])
def test_an_antigravity_turn_that_no_person_typed_never_makes_the_ask_due(agy: Agy, text: str | None) -> None:
    assert [agy.stop(last_input=text) for _ in range(_k() + 2)] == [{}] * (_k() + 2)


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

    assert core.take_nudge_marks(_state(tmp_path), "antigravity", ROOT) == ["write"]
    assert core.take_nudge_marks(_state(tmp_path), "antigravity", SUBAGENT) == []


def test_a_failed_antigravity_tool_call_leaves_no_mark(agy: Agy, tmp_path: Path) -> None:
    agy.tool("create_note", SAVED, error="tool call failed: permission denied")
    agy.tool("create_note", json.dumps({"success": False, "error": {"code": "rejected"}}))

    assert core.take_nudge_marks(_state(tmp_path), "antigravity", ROOT) == []


def test_a_call_without_a_root_conversation_records_no_mark(agy: Agy, tmp_path: Path) -> None:
    event = _agy_tool("create_note", SAVED)
    del event["rootConversationId"]

    _run(tool_result_hook, "antigravity", event, agy.monkeypatch, agy.capsys)

    assert core.take_nudge_marks(_state(tmp_path), "antigravity", ROOT) == []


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


def test_only_a_client_whose_prompt_hook_adds_text_lets_a_reminder_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_CAPTURE_NUDGE_DELIVERY", "next-turn")
    found = {}
    for client in ("antigravity", "grok"):
        monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", client)
        found[client] = hook._delivery()

    assert found == {"antigravity": "next-turn", "grok": "stop"}


@pytest.mark.parametrize("level", ["light", "balanced"])
def test_below_maximal_the_antigravity_hooks_ask_for_nothing(
    agy: Agy, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    monkeypatch.setenv("EVERMATTER_PROMINENCE", level)
    turns = hook._EPISODE_ASK_PRESETS[level][0] + 1

    assert [agy.stop() for _ in range(turns)] == [{}] * turns


# ---- Grok Build ----


def _mcp_output(name: str, text: str) -> dict:
    """`ToolOutput::MCP(MCPOutput { output: MCPOutputDetails::OkayOutput(text), .. })`, whose `type` tag and false
    flags serde writes and leaves out in this way."""
    return {"type": "MCP", "tool_name": name, "server_name": "evermatter", "output": {"OkayOutput": text}}


def _mcp_error(name: str, text: str) -> dict:
    """`MCPOutput::errored`: `MCPOutputDetails::Error(text)` with `is_error`."""
    return {**_mcp_output(name, text), "output": {"Error": text}, "is_error": True}


def _grok_tool(name: str, result: str | dict = SAVED, *, args=None, cut: bool = False) -> dict:  # noqa: ANN001
    """`HookPayload::PostToolUse` in its envelope. A string `result` is the tool's text; `cut` gives the string
    that `truncate_payload` leaves of a value over the hook limit."""
    output: object = _mcp_output(name, result) if isinstance(result, str) else result
    if cut:
        output = json.dumps(output)[:-20] + " [truncated]"
    return {
        "hookEventName": "post_tool_use",
        "hook_event_name": "PostToolUse",
        "sessionId": GROK_SESSION,
        "cwd": "/work",
        "workspaceRoot": "/work",
        "toolName": GROK_TOOL.format(name),
        "toolUseId": "call-1",
        # Recorded from Grok Build 1.0.116: it calls an MCP tool through a tool of its own.
        "toolInput": {"tool_name": GROK_TOOL.format(name), "tool_input": args or {}},
        "toolResult": output,
        "tool_response": output,
        "toolInputTruncated": False,
        "toolResultTruncated": cut,
        "isBackgrounded": False,
    }


def _grok_prompt(
    text: str = TYPED, *, prompt_id: str | None = "3f1c9a52-7f0e-4a86-9a55-0a4c1d3b7e21", subagent: str | None = None
) -> dict:
    """`HookPayload::UserPromptSubmit { prompt, subagent_type }` in its envelope, which carries `promptId`."""
    event = {
        "hookEventName": "user_prompt_submit",
        "hook_event_name": "UserPromptSubmit",
        "sessionId": GROK_SESSION,
        "prompt": text,
    }
    if prompt_id is not None:
        event["promptId"] = prompt_id
    if subagent is not None:
        event["subagentType"] = subagent
    return event


def _grok_stop(
    *, reason: str = "end_turn", active: bool = False, message: str | None = SUBSTANTIVE, subagent: str | None = None,
) -> dict:
    """`HookPayload::Stop` in its envelope."""
    event = {
        "hookEventName": "stop",
        "hook_event_name": "Stop",
        "sessionId": GROK_SESSION,
        "reason": reason,
        "stopHookActive": active,
    }
    if message is not None:
        event["lastAssistantMessage"] = message
    if subagent is not None:
        event["subagentType"] = subagent
    return event


class Grok:
    def __init__(self, clock: dict[str, float], monkeypatch: pytest.MonkeyPatch, capsys) -> None:  # noqa: ANN001
        self.clock, self.monkeypatch, self.capsys = clock, monkeypatch, capsys

    def tool(self, *args, **kwargs) -> str:  # noqa: ANN002, ANN003
        return _run(tool_result_hook, "grok", _grok_tool(*args, **kwargs), self.monkeypatch, self.capsys)

    def prompt(self, *args, **kwargs) -> None:  # noqa: ANN002, ANN003
        """Grok blocks a prompt on some hook replies, so its prompt hook says nothing."""
        event = _grok_prompt(*args, **kwargs)
        assert _run(retrieve_hook, "grok", event, self.monkeypatch, self.capsys) == ""

    def turn(self, **kwargs) -> dict | None:  # noqa: ANN003
        """A turn that the person typed: the prompt, then the Stop that ends it."""
        self.prompt()
        return self.stop(**kwargs)

    def stop(self, **kwargs) -> dict | None:  # noqa: ANN003
        out = _run(hook, "grok", _grok_stop(**kwargs), self.monkeypatch, self.capsys)
        self.clock["now"] += 1000
        return json.loads(out) if out else None


@pytest.fixture
def grok(maximal: dict[str, float], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Grok:
    return Grok(maximal, monkeypatch, capsys)


def _is_capture_reminder(reply: dict | None) -> bool:
    return bool(reply) and reply["reason"].startswith("[Evermatter capture check]")


def test_the_end_of_a_grok_helper_is_not_asked_for_a_save(grok: Grok) -> None:
    """A helper reports to the turn that started it. Asked itself, it would save beside that turn, or repeat its report."""
    assert grok.stop(subagent="general-purpose") is None
    assert _is_capture_reminder(grok.stop())


def test_a_grok_helpers_save_counts_for_the_turn_that_started_it(grok: Grok, tmp_path: Path) -> None:
    """The client runs a helper in a session of its own, so its save would otherwise be asked for once more."""
    saved = {**_grok_tool("create_note", args={"title": "n"}), "sessionId": "helper-session", "subagentType": "general-purpose"}
    assert _run(tool_result_hook, "grok", saved, grok.monkeypatch, grok.capsys) == ""

    # Recorded from Grok Build 1.0.116: the reply of the call that started the helper names the helper's session.
    result = {"type": "SubagentCompleted", "output": "Kept.", "subagent_id": "helper-session"}
    ended = {**_grok_tool("x", result), "toolName": "spawn_subagent", "toolInput": {"prompt": "Keep it.", "background": False}}
    assert _run(tool_result_hook, "grok", ended, grok.monkeypatch, grok.capsys) == ""

    assert core.take_nudge_marks(tmp_path / "state", "grok", "helper-session") == []
    assert grok.stop() is None
    assert _is_capture_reminder(grok.stop())  # it answers one Stop only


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
        replies.append(grok.turn())

    assert replies[:-1] == [None] * (_k() - 1)
    assert _is_episode_ask(replies[-1])
    assert replies[-1]["decision"] == "block"
    assert episode_capture.hook_key("grok", GROK_SESSION) in replies[-1]["reason"]


@pytest.mark.parametrize("reason", ["cancelled", "error", "session_end"])
def test_a_grok_stop_that_is_not_a_finished_turn_gets_nothing(grok: Grok, reason: str) -> None:
    for _ in range(_k() - 1):
        grok.tool("create_note", args={"title": "n"})
        grok.turn()
    grok.tool("create_note", args={"title": "n"})

    assert grok.turn(reason=reason) is None  # no ask, and the write mark is still waiting
    assert _is_episode_ask(grok.turn())  # so the next finished turn is the k-th


def test_a_grok_continuation_stop_asks_nothing_and_a_record_there_resets_the_count(grok: Grok) -> None:
    for _ in range(_k() - 1):
        grok.tool("create_note", args={"title": "n"})
        grok.turn()
    grok.tool("save_episode", args={"subject": "Harbor lamp purchase"})

    assert grok.stop(active=True) is None
    replies = []
    for _ in range(_k()):
        grok.tool("create_note", args={"title": "n"})
        replies.append(grok.turn())
    assert not any(_is_episode_ask(reply) for reply in replies[:-1])
    assert _is_episode_ask(replies[-1])


def test_a_short_grok_reply_is_not_a_counted_turn(grok: Grok) -> None:
    replies = [grok.turn(message="Done.") for _ in range(_k() + 3)]

    assert not any(_is_episode_ask(reply) for reply in replies if reply)


@pytest.mark.parametrize("server", ["mcp_evermatter_", "mcp_evermatter_work_", "mcp_evermatter_evermatter_work_"])
def test_another_antigravity_server_never_changes_the_level(agy: Agy, server: str) -> None:
    """The edition's matcher also starts the hook for a server whose name begins with the plugin's."""
    agy.monkeypatch.delenv("EVERMATTER_PROMINENCE")
    agy.tool("read_instructions", json.dumps(_engagement("light")))
    event = _agy_tool("read_instructions", json.dumps(_engagement("maximal")))
    event["toolCall"]["name"] = server + "read_instructions"

    _run(tool_result_hook, "antigravity", event, agy.monkeypatch, agy.capsys)

    assert hook._prominence() == "light"


def test_another_grok_server_never_changes_the_level(grok: Grok, monkeypatch: pytest.MonkeyPatch) -> None:
    """Grok Build searches for the matcher in the name, so it starts the hook for `work-evermatter` too."""
    monkeypatch.delenv("EVERMATTER_PROMINENCE")
    grok.tool("read_instructions", json.dumps(_engagement("light")))
    event = _grok_tool("read_instructions", json.dumps(_engagement("maximal")))
    named = [key for key in ("toolName", "tool_name") if key in event]
    assert named
    event.update(dict.fromkeys(named, "work-evermatter__read_instructions"))

    _run(tool_result_hook, "grok", event, monkeypatch, grok.capsys)

    assert hook._prominence() == "light"


@pytest.mark.parametrize(
    "result",
    [
        json.dumps(_engagement("light")),
        "Your instructions follow.\n" + json.dumps(_engagement("light")),
        # A text over Grok's MCP limit is cut and gets a notice; the members before the cut are whole.
        json.dumps({**_engagement("light"), "workflow": "x" * 50})[:-20] + "\n\n[MCP output truncated: showing first 1 KB]",
        json.dumps(_engagement("light", context="conversation")),
    ],
    ids=["whole", "after prose", "cut text", "conversation context"],
)
def test_a_grok_result_teaches_the_saved_coding_level(
    grok: Grok, monkeypatch: pytest.MonkeyPatch, result: str
) -> None:
    monkeypatch.delenv("EVERMATTER_PROMINENCE")

    grok.tool("read_instructions", result)

    assert (hook._prominence(), retrieve_hook._prominence()) == ("light", "light")


@pytest.mark.parametrize(("cut", "read"), [
    ('{"level": "light", "bytes": 12', {"level": "light"}),  # the whole number can be 125
    ('{"bytes": 125, "level": "light"', {"bytes": 125, "level": "light"}),
    ('{"bytes": 125, "level": "lig', {"bytes": 125}),
])
def test_a_cut_reply_gives_only_the_members_that_stand_whole(cut: str, read: dict) -> None:
    assert tool_result_hook._leading_object(cut + "\n\n[MCP output truncated: showing first 1 KB]") == read


def _changed_to(level: str) -> str:
    return json.dumps({"settings": [{"name": "involvement", "value": level, "applies": "coding"}]})


@pytest.mark.parametrize("wrapped", [True, False], ids=["as Grok sends it", "arguments alone"])
def test_a_level_that_the_person_sets_in_grok_is_learned_at_once(
    grok: Grok, monkeypatch: pytest.MonkeyPatch, wrapped: bool
) -> None:
    monkeypatch.delenv("EVERMATTER_PROMINENCE")
    arguments = {"change": {"involvement": "light"}, "why": "The person asked."}
    event = _grok_tool("memory_settings", _changed_to("light"), args=arguments)
    if not wrapped:
        event["toolInput"] = arguments

    _run(tool_result_hook, "grok", event, monkeypatch, grok.capsys)

    assert hook._prominence() == "light"


@pytest.mark.parametrize(
    ("name", "arguments", "marks"),
    [
        ("create_note", {"title": "n"}, ["write"]),
        ("create_note", {"title": "n", "preview": True}, []),
        ("manage_memory", {"operation": "connections.create_entity", "arguments": {"name": "n"}}, ["write"]),
        ("manage_memory", {"operation": "connections.resolve_entity", "arguments": {"name": "n"}}, []),
    ],
    ids=["save", "preview", "save behind an operation", "read behind an operation"],
)
def test_grok_marks_a_save_by_the_arguments_inside_its_wrapper(
    grok: Grok, tmp_path: Path, name: str, arguments: dict, marks: list[str]
) -> None:
    grok.tool(name, args=arguments)

    assert core.take_nudge_marks(tmp_path / "state", "grok", GROK_SESSION) == marks


#: What each client puts in place of a long reply, recorded from Antigravity CLI 1.6.2 and Grok Build 1.0.116.
def _cut_agy(path: Path, whole: str) -> str:
    return (
        "The tool's output was truncated due to being too long. You can find the full output in a file at "
        f"file://{path}.\n\nHere is a preview with the middle of the output truncated:\n{whole[:40]}...{whole[-20:]}"
    )


def _cut_grok(path: Path, whole: str) -> str:
    return (
        f"{whole[:40]}\n\n[MCP output truncated: showing first 19.5 KB of 25.6 KB. Full output written to: {path}. "
        "The full output is valid JSON with a very long line, so grep/read_file are ineffective on it.]"
    )


def _long_reply(client: str, folder: Path, kept: Path) -> dict:
    """A `read_instructions` event whose reply the client cut and kept at `kept`; `folder` is the conversation's."""
    whole = json.dumps({"contract_version": "2026-10-08.1", **_engagement("light"), "workflow": "x" * 50})
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text(whole, encoding="utf-8")
    if client == "grok":
        event = _grok_tool("read_instructions", _cut_grok(kept, whole))
        return {**event, "transcriptPath": str(folder / "updates.jsonl")}
    return {**_agy_tool("read_instructions", _cut_agy(kept, whole)), "artifactDirectoryPath": str(folder)}


KEPT = {"antigravity": ".system_generated/steps/3/output.txt", "grok": "mcp/call-426179e0-10.json"}


@pytest.mark.parametrize("client", sorted(KEPT))
def test_a_reply_that_the_client_cut_teaches_the_level_from_the_file_it_kept(
    maximal: dict[str, float], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, client: str
) -> None:
    monkeypatch.delenv("EVERMATTER_PROMINENCE")
    folder = tmp_path / "sessions" / "%2Fwork" / "conversation-1"

    _run(tool_result_hook, client, _long_reply(client, folder, folder / KEPT[client]), monkeypatch, capsys)

    assert hook._prominence() == "light"


@pytest.mark.parametrize("where", ["another folder", "through dots", "through a link", "missing"])
@pytest.mark.parametrize("client", sorted(KEPT))
def test_a_cut_reply_reads_no_file_outside_the_conversation_and_survives_a_missing_one(
    maximal: dict[str, float], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path,
    client: str, where: str,
) -> None:
    monkeypatch.delenv("EVERMATTER_PROMINENCE")
    folder, outside = tmp_path / "conversation-1", tmp_path / "conversation-2"
    folder.mkdir()
    kept = {
        "another folder": outside / "reply.json",
        "through dots": folder / ".." / "conversation-2" / "reply.json",
        "through a link": folder / "link" / "reply.json",
        "missing": folder / "reply.json",
    }[where]
    outside.mkdir()
    if where == "through a link":
        (folder / "link").symlink_to(outside, target_is_directory=True)
    event = _long_reply(client, folder, kept)
    if where == "missing":
        kept.unlink()

    _run(tool_result_hook, client, event, monkeypatch, capsys)

    assert core.stored_hook_cadence(_state(tmp_path, client)) is None


@pytest.mark.parametrize(
    "event",
    [
        _grok_tool("read_instructions", json.dumps(_engagement("light"))[:60]),
        _grok_tool("read_instructions", _mcp_error("read_instructions", json.dumps(_engagement("light")))),
        _grok_tool("read_instructions", json.dumps(_engagement("light")), cut=True),
        _grok_tool("read_instructions", {"type": "Text", "text": json.dumps(_engagement("light"))}),
        _grok_tool("read_instructions", json.dumps(_engagement("light", context="conversation", operator_override="off"))),
    ],
    ids=["cut inside the level", "error", "cut payload", "another output type", "operator's level"],
)
def test_a_grok_result_that_proves_no_saved_level_teaches_none(
    grok: Grok, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event: dict
) -> None:
    monkeypatch.delenv("EVERMATTER_PROMINENCE")

    assert _run(tool_result_hook, "grok", event, monkeypatch, grok.capsys) == ""

    assert core.stored_hook_cadence(tmp_path / "state") is None


@pytest.mark.parametrize(
    "event",
    [
        _grok_tool("save_episode", REFUSED),
        _grok_tool("save_episode", "Nothing was saved.\n" + REFUSED),
        _grok_tool("save_episode", _mcp_error("save_episode", "connection closed")),
        _grok_tool("save_episode", "The server gave no structured reply."),
        _grok_tool("save_episode", SAVED, cut=True),
    ],
    ids=["refusal", "refusal after prose", "error", "no payload", "cut payload"],
)
def test_a_grok_call_that_proves_no_save_leaves_no_mark(
    grok: Grok, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event: dict
) -> None:
    _run(tool_result_hook, "grok", event, monkeypatch, grok.capsys)

    assert core.take_nudge_marks(tmp_path / "state", "grok", GROK_SESSION) == []


@pytest.mark.parametrize("client", sorted(KEPT))
def test_a_refused_save_that_names_a_file_leaves_no_mark(
    grok: Grok, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, client: str
) -> None:
    # A whole reply can name a file of the conversation's folder. Without the client's cut notice, that file is no reply.
    folder = tmp_path / "conversation-1"
    folder.mkdir()
    (folder / "draft.json").write_text(SAVED)
    refusal = json.dumps({"error": {"code": "NOTE_INVALID", "message": f"Nothing was saved: {folder}/draft.json is no page."}})
    if client == "grok":
        event, session = {**_grok_tool("save_episode", refusal), "transcriptPath": str(folder / "updates.jsonl")}, GROK_SESSION
    else:
        event, session = {**_agy_tool("save_episode", refusal), "artifactDirectoryPath": str(folder)}, ROOT

    _run(tool_result_hook, client, event, monkeypatch, grok.capsys)

    assert core.take_nudge_marks(_state(tmp_path, client), client, session) == []


@pytest.mark.parametrize(
    "prompt",
    [
        *({"text": text} for text in MACHINE_TEXTS.values()),
        # Grok names the origin of a prompt that it starts itself in `promptId`; the text can be plain.
        {"prompt_id": "task-completed-7"},
        {"prompt_id": "notifications-7"},
        {"prompt_id": "scheduler-fired-7"},
        {"subagent": "explore"},
    ],
    ids=[*MACHINE_TEXTS, "finished task", "plain notification", "schedule", "subagent"],
)
def test_a_grok_prompt_that_no_person_typed_never_makes_the_ask_due(grok: Grok, prompt: dict) -> None:
    for _ in range(_k() + 2):
        grok.prompt(**prompt)
        grok.tool("create_note", args={"title": "n"})
        assert grok.stop() is None


@pytest.mark.parametrize("level", ["light", "balanced"])
def test_below_maximal_the_grok_hooks_ask_for_nothing(
    grok: Grok, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    monkeypatch.setenv("EVERMATTER_PROMINENCE", level)
    turns = hook._EPISODE_ASK_PRESETS[level][0] + 1

    assert [grok.turn() for _ in range(turns)] == [None] * turns


def test_at_off_a_grok_prompt_leaves_no_mark(grok: Grok, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "off")

    grok.prompt()

    assert core.take_nudge_marks(tmp_path / "state", "grok", GROK_SESSION) == []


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
