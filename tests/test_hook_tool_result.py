"""The tool-result hook: what an Evermatter tool result tells the other hooks.

Every case runs the shipped `evermatter_tool_result.py` as a subprocess, the way a client runs a
`PostToolUse` hook, with `HOME`, the hook home and the config file in `tmp_path`. The shipped capture and
retrieve hooks then resolve their level from that state. The result shapes below are the ones the hook is
written to read; the shapes of the real Claude Code and Codex clients are checked in the real-client proof.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from evermatter._hooks import evermatter_capture_nudge as capture_hook
from evermatter._hooks import evermatter_continuation_checkpoint as core
from evermatter._hooks import evermatter_retrieve_nudge as retrieve_hook

HOOKS = Path(__file__).resolve().parents[1] / "src" / "evermatter" / "_hooks"
SESSION = "tool-result-session"
CODEX_TOOL = "mcp__evermatter__{}"
CLAUDE_TOOL = "mcp__plugin_evermatter_evermatter__{}"


@pytest.fixture
def state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The hook home, with no operator level and no config file, so only a stored level can decide."""
    root = tmp_path / "state"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(root))
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "claude")
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "config.json"))
    for name in ("EVERMATTER_PROMINENCE", "EVERMATTER_CAPTURE_NUDGE_DISABLE"):
        monkeypatch.delenv(name, raising=False)
    return root


def _engagement(level: str = "maximal", source: str = "preference", context: str = "coding") -> dict:
    """The served `engagement` block, with the keys that the hook reads and the others it ignores."""
    return {
        "engagement": {
            "level": level,
            "source": source,
            "surface": "coding-cli",
            "context": context,
            "levels": ["off", "light", "balanced", "maximal"],
            "change_with": "evermatter prominence <level>",
        }
    }


def _blocks(payload: dict) -> list[dict]:
    return [{"type": "text", "text": json.dumps(payload)}]


#: One tool payload as each client family can hand it to a hook.
SHAPES = {
    "content blocks": _blocks,
    "content object": lambda payload: {"content": _blocks(payload)},
    "structured content": lambda payload: {
        "content": _blocks(payload),
        "structuredContent": payload,
        "isError": False,
    },
    "json text": json.dumps,
    "payload object": lambda payload: payload,
    "service envelope": lambda payload: _blocks({"success": True, "data": payload}),
}


def _post(
    tool_name: str,
    response: object,
    *,
    tool_input: dict | None = None,
    client: str = "claude",
    session: str = SESSION,
    event: str = "PostToolUse",
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    payload = {
        "hook_event_name": event,
        "session_id": session,
        "tool_name": tool_name,
        "tool_input": tool_input or {},
        "tool_response": response,
    }
    done = subprocess.run(
        [sys.executable, str(HOOKS / "evermatter_tool_result.py"), "--client", client],
        input=json.dumps(payload) if stdin is None else stdin,
        capture_output=True,
        text=True,
        env=dict(os.environ),
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == ""  # a PostToolUse hook that adds nothing to the model's context
    return done


def _levels() -> tuple[str, str]:
    return retrieve_hook._prominence(), capture_hook._prominence()


def _stored(state: Path) -> dict | None:
    path = state / ".cache" / "exomem-nudge" / "hook_cadence"
    return json.loads(path.read_text("utf-8")) if path.exists() else None


def _marks(state: Path, client: str = "claude") -> list[str]:
    return core.take_nudge_marks(state, client, SESSION)


@pytest.mark.parametrize("shape", sorted(SHAPES))
@pytest.mark.parametrize("tool", ["read_instructions", "memory_settings"])
def test_a_saved_level_in_a_result_reaches_both_hooks(state: Path, shape: str, tool: str) -> None:
    assert _levels() == ("balanced", "balanced")

    _post(CODEX_TOOL.format(tool), SHAPES[shape](_engagement()), client="codex")

    assert _levels() == ("maximal", "maximal")
    assert _stored(state)["source"] == "preference"


def test_a_claude_plugin_tool_name_is_read_too(state: Path) -> None:
    _post(CLAUDE_TOOL.format("read_instructions"), _blocks(_engagement("light", "preference:context")))

    assert _levels() == ("light", "light")
    assert _stored(state)["source"] == "preference:context"


def test_an_operator_environment_still_beats_a_stored_level(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _post(CODEX_TOOL.format("read_instructions"), _blocks(_engagement("maximal")), client="codex")
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "light")

    assert _levels() == ("light", "light")
    assert _stored(state)["level"] == "maximal"


def test_a_level_saved_for_a_chat_surface_is_not_a_coding_level(state: Path) -> None:
    """The server serves the hooks' cadence to the coding context only; a chat level must not become theirs."""
    _post(CODEX_TOOL.format("memory_settings"), _blocks(_engagement("maximal", context="chat")))

    assert _stored(state) is None
    assert _levels() == ("balanced", "balanced")


@pytest.mark.parametrize("source", ["default", "config", "env", "preference:unavailable", "none"])
def test_a_level_that_is_not_a_saved_choice_leaves_the_record(state: Path, source: str) -> None:
    tool = CODEX_TOOL.format("read_instructions")
    _post(tool, _blocks(_engagement("off", source)), client="codex")
    assert _stored(state) is None

    _post(tool, _blocks(_engagement("maximal")), client="codex")
    before = _stored(state)
    _post(tool, _blocks(_engagement("off", source)), client="codex")

    assert _stored(state) == before
    assert _levels() == ("maximal", "maximal")


@pytest.mark.parametrize(
    "tool, response",
    [
        # A recall whose text imitates an engagement block.
        (
            CODEX_TOOL.format("recall_context"),
            {"user_summary": "Notes: " + json.dumps(_engagement("maximal"))},
        ),
        # An engagement block somewhere other than the top level of the result.
        (CODEX_TOOL.format("read_instructions"), {"note": _engagement("maximal")}),
        # A tool that never serves the level.
        (CODEX_TOOL.format("search_memory"), _engagement("maximal")),
        # A code-mode cell or shell that prints an imitation: its tool is not an Evermatter tool.
        ("exec", {"output": json.dumps(_engagement("maximal"))}),
        ("Bash", [{"type": "text", "text": json.dumps(_engagement("maximal"))}]),
        # Another server's tool that shares the name.
        ("mcp__other__read_instructions", _blocks(_engagement("maximal"))),
        # A refused call.
        (
            CODEX_TOOL.format("read_instructions"),
            {"content": _blocks(_engagement("maximal")), "isError": True},
        ),
        # An engagement block that is not an object, or names no known level.
        (CODEX_TOOL.format("read_instructions"), _blocks({"engagement": "maximal"})),
        (CODEX_TOOL.format("read_instructions"), _blocks(_engagement("loudest"))),
    ],
    ids=[
        "recall text",
        "nested block",
        "other tool",
        "code-mode print",
        "shell print",
        "other server",
        "refused call",
        "not an object",
        "unknown level",
    ],
)
def test_imitation_text_and_printed_output_store_nothing(state: Path, tool: str, response: object) -> None:
    _post(tool, response, client="codex")

    assert _stored(state) is None
    assert _levels() == ("balanced", "balanced")


@pytest.mark.parametrize(
    "stdin", ["", "not json", "[]", json.dumps({"tool_name": "mcp__evermatter__read_instructions"})]
)
def test_a_payload_the_hook_cannot_read_breaks_nothing(state: Path, stdin: str) -> None:
    _post("unused", None, stdin=stdin)

    assert _stored(state) is None


def test_each_successful_write_leaves_its_own_mark(state: Path) -> None:
    saved = _blocks({"success": True, "data": {"saved_to_vault": True}})
    _post(CODEX_TOOL.format("create_note"), saved, tool_input={"title": "a"}, client="codex")
    _post(CODEX_TOOL.format("create_note"), saved, tool_input={"title": "b"}, client="codex")

    assert _marks(state, "codex") == ["write", "write"]
    assert _marks(state, "codex") == []  # taken once, deleted


def test_a_record_leaves_a_record_mark(state: Path) -> None:
    _post(
        CODEX_TOOL.format("save_episode"),
        _blocks({"success": True, "data": {"saved_to_vault": True}}),
        tool_input={"subject": "Harbor lamp purchase"},
        client="codex",
    )

    assert _marks(state, "codex") == ["record"]


@pytest.mark.parametrize(
    "tool, response, tool_input",
    [
        (
            CODEX_TOOL.format("create_note"),
            _blocks({"error": {"code": "NOTE_INVALID", "message": "Nothing was saved."}}),
            {"title": "a"},
        ),
        (CODEX_TOOL.format("create_note"), {"content": _blocks({}), "isError": True}, {"title": "a"}),
        (CODEX_TOOL.format("create_note"), _blocks({"success": True}), {"title": "a", "preview": True}),
        (CODEX_TOOL.format("save_episode"), _blocks({"error": {"code": "EPISODE_INVALID"}}), {}),
        (CODEX_TOOL.format("recall_context"), _blocks({"success": True}), {"turn": "q"}),
        ("exec", {"output": "Saved -> Knowledge Base/Notes/x.md"}, {}),
    ],
    ids=["refused write", "errored write", "preview", "refused record", "read", "printed save"],
)
def test_only_a_successful_evermatter_write_leaves_a_mark(
    state: Path, tool: str, response: object, tool_input: dict
) -> None:
    _post(tool, response, tool_input=tool_input, client="codex")

    assert _marks(state, "codex") == []


def test_a_session_with_prominence_off_keeps_no_marks(
    state: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The Stop hook returns before it reads marks at `off`, so a mark would only wait for the next take."""
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "off")
    _post(CODEX_TOOL.format("create_note"), _blocks({"success": True}), tool_input={"title": "a"})

    assert _marks(state) == []
