"""The hook nudges stay short (`shrink-bootstrap`, `shorten-stop-hook-blocks`).

The Stop capture check never carries the capture doctrine: every fire is one short line
that names the incident rules and points at where the full rules live. The retrieval
reminder sends its full text on the session's first fire (and again after a compaction,
which rewrites the context it lived in) and is silent between at `balanced`. The short
forms keep the rule by name, and every text has a byte ceiling.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1] / "src" / "evermatter" / "_hooks"
PLUGIN_HOOKS = Path(__file__).resolve().parents[1] / "plugins" / "claude-code" / "hooks"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, HOOKS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


capture = _load("evermatter_capture_nudge")
retrieve = _load("evermatter_retrieve_nudge")
checkpoint = _load("evermatter_continuation_checkpoint")

#: Byte ceilings for what a hook injects (served-JSON is a few bytes larger).
CEILINGS = {
    # 285 -> 320: advice the user says failed is superseded at once (2026-11-09 dogfood incident).
    # 320 -> 340: the check names the capture setting and memory_settings, and calls its rules its own.
    # 340 -> 365: a rule on replaced decisions had taken the room of the words that say whose rules these are.
    "capture short": (capture.REMINDER_SHORT, 365),
    "held turn": (capture.HELD_TURN, 120),
    # 195 -> 270 (189 -> 268 in use): the ask gains the close sentence, which keeps the
    # live-policy condition, a valid record call and the completion-before-citation rule.
    "episode ask": (capture.EPISODE_ASK, 270),
    # 300 -> 332 (was 272 in use): the two rules the diet dropped (no repeat searches on a recurring
    # reminder, the KB is the source of truth) are restored for at most 60 bytes.
    "retrieval reminder": (retrieve.REMINDER, 332),
    "retrieval pointer": (retrieve.REMINDER_POINTER, 160),
    # 1210 -> 1450 (1428 in use at balanced): the activation head gains the
    # disconnect sentence, so a session whose Evermatter tools vanished is told to say
    # so rather than stay silent (2026-11-23 Cloud disconnect went unnoticed for
    # hours); it is gated on tool discovery so deferred ToolSearch reads connected.
    # Sent on every substantive MCP-mode turn, so growth costs every turn.
    # 1450 -> 1700 (1698 in use): the capture sentence states the rule for what the user says in
    # passing, because after a compaction the agent no longer holds the rule its recall served
    # (2026-11-27: an operational session saved none of the user's stated vision or people).
    # 1700 -> 1760 (1750 in use): the capture sentence names what the user shows, also only in a picture, and how to
    # reach the people they know, so a contact detail that a task uses once is kept too.
    "mcp activation": (retrieve._MCP_ACTIVATION, 1760),
    # Sent only with a prompt that carries a pasted picture. 860 -> 870 (868 in use): a voucher's last day becomes a plan
    # item, and only a password, a key, a card or a login code stays out.
    "picture capture": (retrieve._PICTURE_CAPTURE, 870),
    # 159 in use before the refresh command, which is machine-specific and sent only to a session
    # whose hooks are older than its service, once.
    "stale hooks line": (retrieve._STALE_LINE, 170),
}


@pytest.mark.parametrize("name", CEILINGS)
def test_each_short_nudge_stays_under_its_ceiling(name):
    text, ceiling = CEILINGS[name]
    assert len(text.encode("utf-8")) <= ceiling
    assert text.isascii()


def _mcp_fire(text: str) -> str:
    """What the agent reads when the hook blocks in MCP mode (the preamble included)."""
    os.environ["EVERMATTER_RETRIEVE_INJECT"] = "mcp"
    try:
        return capture._capture_reason(text)
    finally:
        del os.environ["EVERMATTER_RETRIEVE_INJECT"]


def test_a_whole_mcp_block_stays_one_short_paragraph():
    """The client prints the whole reason in its block box, so the sum is the budget."""
    key = capture.episode_key("claude", "s-size")
    fires = {
        # 405 -> 470: the preamble grows from "skip silently" to "tell the user".
        # 470 -> 520: the check names where its rules come from.
        # 520 -> 545: as above, for the words that say whose rules these are.
        "capture": (_mcp_fire(capture.REMINDER_SHORT), 545),
        "episode": (_mcp_fire(capture.EPISODE_ASK.replace("{key}", key)), 465),
    }
    for name, (reason, ceiling) in fires.items():
        assert len(reason.encode("utf-8")) <= ceiling, (name, len(reason.encode("utf-8")))
    preamble = _mcp_fire("").strip()
    assert len(preamble.encode("utf-8")) <= 190
    for word in ("tell the user", "not connected", "cannot capture", "read_instructions first"):
        assert word in preamble
    # A disconnect is never skipped silently: the user hears nothing is saved.
    assert "Skip" not in preamble


def test_the_activation_texts_keep_the_disconnect_sentence(monkeypatch):
    """A cut that drops it quietly re-creates the 2026-11-23 silent-disconnect
    incident: tools vanish, the agent carries on, the user hears nothing."""
    assert "disconnected" in retrieve._MCP_ACTIVATION
    assert "tell the user" in retrieve._MCP_ACTIVATION
    # The light variant builds its own text; the head must carry the sentence too.
    monkeypatch.setattr(retrieve, "_prominence", lambda: "light")
    assert "disconnected" in retrieve._mcp_activation_text()


def test_the_picture_text_tells_a_client_without_a_path_what_to_do():
    """Without this sentence such a client is asked for a call that it cannot make, and nobody hears of the loss."""
    assert "No path? Do only 2 and say the picture was not kept." in retrieve._PICTURE_CAPTURE


def test_the_picture_text_sends_proof_to_evidence():
    """A receipt or a label is proof, and the skill keeps proof as Evidence, never as a Source."""
    assert "for proof such as a receipt or label, save_evidence" in retrieve._PICTURE_CAPTURE


def test_the_per_message_activation_leaves_the_durable_sentence_to_recall():
    assert "Durable includes what they say beside another request" not in retrieve._MCP_ACTIVATION


def test_the_short_capture_check_uses_rules_available_without_a_vault_copy():
    """Installed clients use their skill; tool-only clients use the portable contract.

    A vault reference can be absent even when Evermatter is connected and can capture.
    """
    assert "memory_settings" in capture.REMINDER_SHORT
    assert "read_instructions" in capture.REMINDER_SHORT
    assert "read_memory" not in capture.REMINDER_SHORT


def test_the_checkpoint_context_is_capped_at_two_kib():
    assert checkpoint.MAX_CONTEXT_BYTES == 2048


def test_the_short_capture_check_keeps_the_incident_rules_by_name():
    from evermatter import memory_settings

    text = capture.REMINDER_SHORT
    assert text.startswith("[Evermatter capture check]")
    for rule in (
        "Rules from past save mistakes: ",  # the check calls its rules its own
        "supersede replaced decisions/rules",
        memory_settings.DOMAIN_SETTING,
        "memory_settings",
        "no chat transcripts",
        "edit_note or supersede_note what the user corrects or says failed",
        "intent->Planning",
        "outcome->Records",
        "transient code/test/CI",
    ):
        assert rule in text


def test_the_episode_ask_keeps_the_record_call_the_key_and_the_escape():
    text = capture.EPISODE_ASK
    assert "save_episode" in text
    assert "{key}" in text
    assert "Otherwise do nothing." in text


def test_the_episode_ask_names_enough_fields_for_a_valid_record():
    """An ask that names too few fields yields a call the server refuses (`EPISODE_EMPTY`)."""
    import datetime as dt
    import re

    from evermatter import episode_capture

    named = set(re.findall(r"\b(subject|summary|worked_on|decided|open|said)\b", capture.EPISODE_ASK))
    call = {name: [f"a {name} item"] if name in {"worked_on", "decided", "open"} else f"a {name}" for name in named}
    recap = episode_capture.prepare(
        episode=None,
        when=dt.datetime(2026, 1, 1, tzinfo=dt.UTC),
        audience="owner",
        **{"subject": "s", "summary": "s", **call},
    )
    assert recap.body
    assert {"subject", "summary"} <= named


def test_the_retrieval_texts_keep_recall_the_miss_reading_and_the_skip():
    text = retrieve.REMINDER
    assert "search_memory" in text and "cite" in text
    assert "not found in that scope" in text
    assert "skip" in text
    assert "recall_context" in retrieve.REMINDER_POINTER


def test_the_retrieval_reminder_keeps_the_two_rules_the_diet_once_dropped():
    """Both came from the pre-diet text and prevent a known failure: re-running the same
    search every time a recurring reminder appears, and reading a KB miss as absence."""
    text = retrieve.REMINDER
    assert "source of truth for prior conclusions" in text
    assert "reuse fresh KB context" in text
    assert "when reminded" in text and "repeat" in text


def test_the_maximal_pointer_keeps_the_already_covered_escape():
    pointer = retrieve.REMINDER_POINTER
    assert "already covers" in pointer and "skip" in pointer


def _run(script: str, event: dict, home: Path, **env: str) -> str:
    environment = {
        **os.environ,
        "EVERMATTER_HOOK_HOME": str(home),
        "EVERMATTER_HOOK_CLIENT": "claude",
        **env,
    }
    for name in (
        "EVERMATTER_RETRIEVE_INJECT",
        "KB_RETRIEVE_INJECT",
        "EVERMATTER_SURFACE",
        "EVERMATTER_RETRIEVE_NUDGE_GLOBAL_COOLDOWN_SEC",
    ):
        environment.pop(name, None)
    # Env passed by the caller is authoritative, including a cooldown it sets.
    environment.update(env)
    done = subprocess.run(
        [sys.executable, str(HOOKS / script)],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        env=environment,
        timeout=30,
        check=False,
    )
    return done.stdout.strip()


def _context(out: str) -> str:
    return json.loads(out)["hookSpecificOutput"]["additionalContext"] if out else ""


PROMPT = "Please look at how the depot ledger reconciles and tell me what changed."


def _landing_event(tmp_path: Path, session: str) -> dict:
    """A Stop event whose turn pushed: below `maximal` only a landing is nudged."""
    rows = [
        {"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": "q"}]}},
        {
            "type": "assistant",
            "message": {
                "role": "assistant",
                "content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "git push"}}],
            },
        },
    ]
    transcript = tmp_path / f"{session}.jsonl"
    transcript.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    return {"session_id": session, "transcript_path": str(transcript), "last_assistant_message": "Pushed."}


def test_every_capture_fire_is_the_short_check(tmp_path):
    event = _landing_event(tmp_path, "s-cap")
    env = {
        "EVERMATTER_PROMINENCE": "balanced",
        "EVERMATTER_CAPTURE_NUDGE_COOLDOWN_SEC": "0",
        "EVERMATTER_EPISODE_ASK_TURNS": "0",
    }
    replies = [json.loads(_run("evermatter_capture_nudge.py", event, tmp_path, **env)) for _ in range(3)]

    assert [r["reason"] for r in replies] == [f"{capture.REMINDER_SHORT}\n{capture.HELD_TURN}"] * 3


def test_the_retrieval_reminder_is_once_per_session_at_balanced(tmp_path):
    env = {"EVERMATTER_PROMINENCE": "balanced"}
    first = _context(_run("evermatter_retrieve_nudge.py", {"prompt": PROMPT, "session_id": "s-r"}, tmp_path, **env))
    second = _context(_run("evermatter_retrieve_nudge.py", {"prompt": PROMPT, "session_id": "s-r"}, tmp_path, **env))

    assert first == retrieve.REMINDER
    assert second == ""


def test_the_client_wide_cooldown_still_suppresses_a_second_tab(tmp_path):
    """A fresh session opened inside the client-wide window is not told again what
    another session was just told; it stays eligible and is reminded after the window."""
    env = {"EVERMATTER_PROMINENCE": "balanced"}
    _run("evermatter_retrieve_nudge.py", {"prompt": PROMPT, "session_id": "tab-a"}, tmp_path, **env)
    quiet = _context(_run("evermatter_retrieve_nudge.py", {"prompt": PROMPT, "session_id": "tab-b"}, tmp_path, **env))
    later = _context(
        _run(
            "evermatter_retrieve_nudge.py",
            {"prompt": PROMPT, "session_id": "tab-b"},
            tmp_path,
            EVERMATTER_RETRIEVE_NUDGE_GLOBAL_COOLDOWN_SEC="0",
            **env,
        )
    )

    assert quiet == ""
    assert later == retrieve.REMINDER


def test_retrieval_recovers_when_the_clock_moves_back(tmp_path):
    event = {"prompt": PROMPT, "session_id": "clock-back"}
    env = {"EVERMATTER_PROMINENCE": "balanced", "EVERMATTER_RETRIEVE_NUDGE_GLOBAL_COOLDOWN_SEC": "60"}
    script = "evermatter_retrieve_nudge.py"
    assert _context(_run(script, event, tmp_path, **env)) == retrieve.REMINDER

    directory = tmp_path / ".cache" / "exomem-nudge"
    for name in ("retrieve_clock-back", "retrieve_global"):
        stamp = directory / name
        future = stamp.stat().st_mtime + 3600
        os.utime(stamp, (future, future))

    assert _context(_run(script, event, tmp_path, **env)) == retrieve.REMINDER


def test_capture_recovers_when_the_clock_moves_back(tmp_path):
    event = _landing_event(tmp_path, "clock-back")
    env = {"EVERMATTER_PROMINENCE": "balanced", "EVERMATTER_EPISODE_ASK_TURNS": "0"}
    script = "evermatter_capture_nudge.py"
    assert capture.REMINDER_SHORT in _run(script, event, tmp_path, **env)

    stamp = tmp_path / ".cache" / "exomem-nudge" / "clock-back"
    future = stamp.stat().st_mtime + 3600
    os.utime(stamp, (future, future))

    assert capture.REMINDER_SHORT in _run(script, event, tmp_path, **env)


def test_maximal_follows_the_full_reminder_with_a_pointer_on_every_prompt(tmp_path):
    env = {"EVERMATTER_PROMINENCE": "maximal"}
    texts = [
        _context(_run("evermatter_retrieve_nudge.py", {"prompt": PROMPT, "session_id": "s-m"}, tmp_path, **env))
        for _ in range(3)
    ]

    assert texts == [retrieve.REMINDER, retrieve.REMINDER_POINTER, retrieve.REMINDER_POINTER]


def test_a_lifecycle_event_rearms_both_full_texts(tmp_path):
    session = "s-compact"
    _run(
        "evermatter_retrieve_nudge.py",
        {"prompt": PROMPT, "session_id": session},
        tmp_path,
        EVERMATTER_PROMINENCE="balanced",
    )
    _run(
        "evermatter_capture_nudge.py",
        _landing_event(tmp_path, session),
        tmp_path,
        EVERMATTER_PROMINENCE="balanced",
        EVERMATTER_EPISODE_ASK_TURNS="0",
    )
    state = tmp_path / ".cache" / "exomem-nudge"
    assert {f"retrieve_{session}", session} <= {p.name for p in state.iterdir()}

    checkpoint._rearm_nudges(tmp_path, session)

    # The two once-per-session stamps and the client-wide one go (a session that just
    # compacted is fresh again); the episode counter is not re-armed.
    assert {p.name for p in state.iterdir()} == {f"episode_{session}"}
    again = _context(
        _run(
            "evermatter_retrieve_nudge.py",
            {"prompt": PROMPT, "session_id": session},
            tmp_path,
            EVERMATTER_PROMINENCE="balanced",
        )
    )
    assert again == retrieve.REMINDER


def _isolated_env(tmp_path: Path, client: str, **extra: str) -> dict[str, str]:
    """A hook environment with NO shared-home override: only the client's own
    config-dir variable (or none) decides where the hook keeps its state."""
    keep = {k: v for k, v in os.environ.items() if k.startswith(("PATH", "SYSTEMROOT", "LANG"))}
    return {
        **keep,
        "HOME": str(tmp_path / "home"),
        "USERPROFILE": str(tmp_path / "home"),
        "EVERMATTER_HOOK_CLIENT": client,
        "EVERMATTER_PROMINENCE": "balanced",
        **extra,
    }


def _spawn(script: str, args: list[str], event: dict, env: dict[str, str]) -> str:
    done = subprocess.run(
        [sys.executable, str(HOOKS / script), *args],
        input=json.dumps(event),
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
        cwd=env["HOME"],
    )
    return done.stdout.strip()


@pytest.mark.parametrize(
    ("client", "config_var"),
    [("claude", "CLAUDE_CONFIG_DIR"), ("codex", "CODEX_HOME"), ("claude", None), ("codex", None)],
)
def test_a_real_precompact_rearms_the_retrieval_reminder_under_a_relocated_config_dir(
    tmp_path, client, config_var
):
    """End to end: PreCompact through the checkpoint hook's own entry point, then the
    retrieve hook again. The checkpoint clears the stamps under `resolve_home`, which
    honours CLAUDE_CONFIG_DIR / CODEX_HOME; the nudge hooks must look in the same place
    or the compaction never re-arms them."""
    (tmp_path / "home").mkdir()
    extra = {}
    if config_var:
        config = tmp_path / "relocated-config"
        config.mkdir()
        extra[config_var] = str(config)
    env = _isolated_env(tmp_path, client, **extra)
    session = "s-relocated"
    prompt = {"prompt": PROMPT, "session_id": session}

    first = _context(_spawn("evermatter_retrieve_nudge.py", [], prompt, env))
    quiet = _context(_spawn("evermatter_retrieve_nudge.py", [], prompt, env))
    assert first == retrieve.REMINDER
    assert quiet == ""

    _spawn(
        "evermatter_continuation_checkpoint.py",
        ["--client", client],
        {
            "hook_event_name": "PreCompact",
            "session_id": session,
            "trigger": "auto",
            "cwd": str(tmp_path / "home"),
            "transcript_path": str(tmp_path / "home" / "t.jsonl"),
        },
        env,
    )

    again = _context(_spawn("evermatter_retrieve_nudge.py", [], prompt, env))
    assert again == retrieve.REMINDER


@pytest.mark.parametrize("client", ["claude", "codex", "antigravity", "grok"])
@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"CLAUDE_CONFIG_DIR": "~/cfg-claude"},
        {"CODEX_HOME": "~/cfg-codex"},
        {"CLAUDE_CONFIG_DIR": "", "CODEX_HOME": ""},
        {"EVERMATTER_HOOK_HOME": "~/shared", "CLAUDE_CONFIG_DIR": "/x", "CODEX_HOME": "/y"},
    ],
)
def test_every_hook_resolves_its_home_the_way_the_checkpoint_does(
    tmp_path, monkeypatch, client, environ
):
    """The three standalone scripts cannot import each other, so the resolution is
    mirrored; this pins the mirrors to `resolve_home`, the one definition."""
    for name in ("EVERMATTER_HOOK_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", client)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)

    expected = checkpoint.resolve_home(client)
    assert retrieve._hook_home() == expected
    assert capture._hook_home() == expected


def test_the_plugin_mirrors_stay_byte_identical():
    for name in (
        "evermatter_capture_nudge.py",
        "evermatter_retrieve_nudge.py",
        "evermatter_continuation_checkpoint.py",
    ):
        assert (HOOKS / name).read_bytes() == (PLUGIN_HOOKS / name).read_bytes()
