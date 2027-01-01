"""Canonical native-MCP activation stays transport-free and profile-local."""

from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest
from benchmark_capabilities import require_posix_file_modes

from evermatter import install_hook as installer
from evermatter._hooks import evermatter_capture_nudge as capture
from evermatter._hooks import evermatter_continuation_checkpoint as continuation
from evermatter._hooks import evermatter_retrieve_nudge as retrieve


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in tuple(os.environ):
        if name.startswith(("EVERMATTER_", "KB_", "CODEX_", "CLAUDE_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "absent-config.json"))
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "balanced")


def test_mcp_turn_requests_native_activation_without_transport(monkeypatch, capsys):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    calls = []
    monkeypatch.setattr(
        retrieve, "_gather_hits_with_lane", lambda turn: calls.append(turn) or ([], "none")
    )
    turn = 'Check the decision about the adapter. Keep "this" raw.\nSecond line.'
    monkeypatch.setattr(
        retrieve.sys, "stdin", io.StringIO(json.dumps({"prompt": turn, "session_id": "s"}))
    )
    assert retrieve.main() == 0
    assert calls == []
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "read_instructions" in context and "recall_context" in context
    # Recall is per subject: the text must not cap it at one call per session.
    assert "user's request" in context and "subject" in context and "once" not in context
    assert "already" in context and "do not recall again" in context
    assert continuation.MEMORY_CITATION_GUIDANCE in context


def test_mcp_cadence_survives_session_global_cooldown_and_short_resume(monkeypatch, capsys):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    for session, prompt in (
        ("one", "A substantive question about our adapter decisions"),
        ("one", "continue"),
        ("two", "where were we"),
    ):
        monkeypatch.setattr(
            retrieve.sys,
            "stdin",
            io.StringIO(json.dumps({"prompt": prompt, "session_id": session})),
        )
        assert retrieve.main() == 0
        output = capsys.readouterr().out
        assert output, (session, prompt)


def test_working_set_transport_failure_requests_native_activation(monkeypatch, capsys):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "working_set")
    monkeypatch.setattr(retrieve, "_gather_packet_with_lane", lambda *args: (None, "none"))
    monkeypatch.setattr(
        retrieve.sys,
        "stdin",
        io.StringIO(
            json.dumps({"prompt": "Check the prior decision about the adapter", "session_id": "s"})
        ),
    )
    assert retrieve.main() == 0
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "recall_context" in context and "Evermatter" in context
    assert "already activated" not in context
    assert continuation.MEMORY_CITATION_GUIDANCE in context


def test_native_activation_survives_a_missing_checkpoint_script(monkeypatch, capsys):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")

    def missing_checkpoint():
        raise FileNotFoundError("checkpoint script is not installed")

    monkeypatch.setattr(retrieve, "_state_core", missing_checkpoint)
    monkeypatch.setattr(
        retrieve.sys, "stdin", io.StringIO(json.dumps({"prompt": "continue", "session_id": "s"}))
    )
    assert retrieve.main() == 0
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "recall_context" in context and "user's request" in context


@pytest.mark.parametrize("branch", ["due", "coverage", "door"])
def test_mcp_capture_does_not_resolve_personal_service_credentials(monkeypatch, branch):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    monkeypatch.setenv("EVERMATTER_EPISODE_ASK_TURNS", "1")
    reads = []
    monkeypatch.setattr(capture, "_rest_lane", lambda: reads.append("service"))
    if branch == "due":
        landing = [{"name": "Bash", "input": {"command": "git push"}}]
        assert capture._episode_ask("s", landing, True, "balanced") is not None
    elif branch == "coverage":
        state = capture._read_episode_state(capture._episode_state_path("s"))
        state["workflow_episode"] = "candidate-episode"
        capture._coverage_ask(state, 10**12, 0)
    else:
        assert capture._episode_door("inspect", "episode") is None
    assert reads == []


@pytest.mark.parametrize("module", [retrieve, capture])
def test_named_codex_profile_binds_nudge_state(monkeypatch, tmp_path, module):
    profile = tmp_path / "named-codex"
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "codex")
    monkeypatch.setenv("CODEX_HOME", str(profile))
    assert module._hook_home() == profile


@pytest.mark.parametrize("module", [retrieve, capture, continuation])
@pytest.mark.parametrize("available", [True, False])
def test_platform_home_binding_never_falls_back_to_an_inherited_home(
    monkeypatch, tmp_path, module, available
):
    """A directory-compatible command must still isolate every hook's state."""
    inherited = tmp_path / "other-profile"
    platform = tmp_path / "plugin state"
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(inherited))
    if available:
        monkeypatch.setenv("CLAUDE_PLUGIN_DATA", str(platform))
    payload = {"prompt": "continue", "session_id": "platform-binding"}
    observed = []
    if module is continuation:
        monkeypatch.setattr(module.sys, "stdin", io.TextIOWrapper(io.BytesIO(b"{}")))
        # The hook passes its command-line home as a flag, which applies after the environment rename.
        monkeypatch.setattr(
            module, "dispatch_event", lambda client, data, *, flags: observed.append(flags)
        )
    else:
        monkeypatch.setattr(module.sys, "stdin", io.StringIO(json.dumps(payload)))
    args = ["--client", "claude", "--hook-home-env", "CLAUDE_PLUGIN_DATA"]
    if module is not continuation:
        args += ["--activation-mode", "mcp"]
    assert module.main(args) == 0
    assert not inherited.exists()
    if available:
        if module is continuation:
            assert observed, "The bound continuation event was not dispatched"
        env = observed[0] if module is continuation else os.environ
        assert env["EVERMATTER_HOOK_HOME"] == str(platform)
    else:
        assert not observed
        assert os.environ["EVERMATTER_HOOK_HOME"] == str(inherited)


@pytest.mark.parametrize("client", ["claude", "codex"])
@pytest.mark.skipif(os.name == "nt", reason="Unix shell quoting and filename bytes")
def test_installed_mcp_commands_bind_shared_scripts_to_each_profile(tmp_path, client):
    shared = tmp_path / 'shared hooks "quoted" $literal `literal`'
    profiles = [tmp_path / 'profile one "quote" $literal', tmp_path / "profile two"]
    for home in profiles:
        settings = home / ("hooks.json" if client == "codex" else "settings.json")
        report = installer.install_hook(
            hook_dir=shared, settings_path=settings, client=client, activation_mode="mcp"
        )
        assert report["hook_home"] == str(home)
        prompt = next(item for item in report["installed"] if item["event"] == "UserPromptSubmit")
        args = shlex.split(prompt["command"])
        assert args[args.index("--hook-home") + 1] == str(home)
        assert args[args.index("--client") + 1] == client
        env = {
            **os.environ,
            "EVERMATTER_HOOK_HOME": str(tmp_path / "wrong"),
            "EVERMATTER_HOOK_CLIENT": "claude",
        }
        result = subprocess.run(
            prompt["command"],
            shell=True,
            input=json.dumps(
                {
                    "hook_event_name": "UserPromptSubmit",
                    "session_id": "same-session",
                    "prompt": "continue",
                }
            ),
            text=True,
            capture_output=True,
            env=env,
            check=True,
        )
        context = json.loads(result.stdout)["hookSpecificOutput"]["additionalContext"]
        assert "Evermatter" in context
        assert continuation.MEMORY_CITATION_GUIDANCE in context
        assert (home / "evermatter-retrieve-nudge.log").is_file()
        health = installer.check_hooks(
            clients=(client,), hook_dir=shared, settings_path=settings, activation_mode="mcp"
        )
        assert health["success"]
        row = health["clients"][0]
        assert row["activation_mode"] == "mcp" and row["runtime_activation"] == "unverified"
        assert row["logs"]["retrieve"]["path"] == str(home / "evermatter-retrieve-nudge.log")
    assert not (tmp_path / "wrong").exists()


def test_activation_health_rejects_changed_mode_and_home(tmp_path):
    home = tmp_path / "profile"
    settings, hooks = home / "hooks.json", tmp_path / "shared"
    installer.install_hook(
        hook_dir=hooks, settings_path=settings, client="codex", activation_mode="mcp"
    )
    assert not installer.check_hooks(
        clients=("codex",), hook_dir=hooks, settings_path=settings, activation_mode="working-set"
    )["success"]
    config = json.loads(settings.read_text())
    config["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"] += " --hook-home wrong"
    settings.write_text(json.dumps(config))
    assert not installer.check_hooks(
        clients=("codex",), hook_dir=hooks, settings_path=settings, activation_mode="mcp"
    )["success"]


def test_mode_cli_installs_and_checks_same_profile(tmp_path):
    from evermatter.__main__ import _install_hook_main

    args = [
        "--client",
        "codex",
        "--hook-dir",
        str(tmp_path / "shared"),
        "--settings",
        str(tmp_path / "profile" / "hooks.json"),
        "--activation-mode",
        "mcp",
        "--json",
    ]
    assert _install_hook_main(args) == 0
    assert _install_hook_main([*args, "--check"]) == 0


def test_mode_cli_names_the_bound_profile_log_path(tmp_path, capsys):
    from evermatter.__main__ import _install_hook_main

    home = tmp_path / "profile"
    assert (
        _install_hook_main(
            [
                "--client",
                "codex",
                "--settings",
                str(home / "hooks.json"),
                "--activation-mode",
                "mcp",
            ]
        )
        == 0
    )
    assert f"{home}/evermatter-retrieve-nudge.log" in capsys.readouterr().out


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_activation_default_config_uses_client_profile_not_shared_hook_home(
    monkeypatch, tmp_path, client
):
    home = tmp_path / "named-profile"
    monkeypatch.setenv("CODEX_HOME" if client == "codex" else "CLAUDE_CONFIG_DIR", str(home))
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(tmp_path / "wrong-shared"))
    report = installer.install_hook(client=client, activation_mode="mcp")
    assert report["settings"] == str(
        home / ("hooks.json" if client == "codex" else "settings.json")
    )
    assert not (tmp_path / "wrong-shared").exists()
    assert installer.check_hooks(clients=(client,), activation_mode="mcp")["success"]


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_installed_capture_and_continuation_keep_same_session_in_separate_homes(tmp_path, client):
    if os.name == "nt" and client == "claude":
        pytest.skip("Claude wrapper subprocess requires a Unix shell")
    hooks = tmp_path / "shared-scripts"
    session = "same-session"
    for home in (tmp_path / "profile-one", tmp_path / "profile-two"):
        report = installer.install_hook(
            client=client,
            hook_dir=hooks,
            settings_path=home / ("hooks.json" if client == "codex" else "settings.json"),
            activation_mode="mcp",
        )
        transcript = home / "turn.jsonl"
        text = "The adapter decision and its follow-up are settled. " * 12
        if client == "codex":
            rows = [
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": "Review our adapter decision"}],
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "namespace": "mcp__exomem__",
                        "name": "save_episode",
                        "arguments": json.dumps({"episode": "episode-s"}),
                        "call_id": "record-1",
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call_output",
                        "call_id": "record-1",
                        "output": 'Wall time: 0.01 seconds\nOutput: {"success":true}',
                    },
                },
                {
                    "type": "response_item",
                    "payload": {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": text}],
                    },
                },
            ]
        else:
            rows = [
                {
                    "type": "user",
                    "message": {"role": "user", "content": "Review our adapter decision"},
                },
                {
                    "type": "assistant",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "record-1",
                                "name": "mcp__exomem__save_episode",
                                "input": {"episode": "episode-s"},
                            },
                            {"type": "text", "text": text},
                        ],
                    },
                },
            ]
        transcript.write_text("\n".join(json.dumps(row) for row in rows))
        env = {
            **os.environ,
            "EVERMATTER_HOOK_HOME": str(tmp_path / "wrong"),
            "EVERMATTER_HOOK_CLIENT": "claude",
            "EVERMATTER_RETRIEVE_INJECT": "working_set",
        }
        stop = next(item for item in report["installed"] if item["event"] == "Stop")
        result = subprocess.run(
            stop["commandWindows"] if os.name == "nt" else stop["command"],
            shell=True,
            input=json.dumps(
                {
                    "hook_event_name": "Stop",
                    "session_id": session,
                    "transcript_path": str(transcript),
                    "last_assistant_message": text,
                    "stop_hook_active": False,
                }
            ),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        assert result.stdout == ""
        state = home / ".cache" / "evermatter-nudge" / f"episode_{session}"
        assert json.loads(state.read_text())["substantive_since_record"] == 0
        compact = next(item for item in report["installed"] if item["event"] == "PreCompact")
        result = subprocess.run(
            compact["commandWindows"] if os.name == "nt" else compact["command"],
            shell=True,
            input=json.dumps(
                {
                    "hook_event_name": "PreCompact",
                    "session_id": session,
                    "trigger": "manual",
                    "cwd": str(home),
                    "transcript_path": str(transcript),
                }
            ),
            capture_output=True,
            text=True,
            env=env,
            check=True,
        )
        root = continuation.client_state_root(home, client)
        assert list(root.glob("*/current.json"))
    assert not (tmp_path / "wrong").exists()
    assert not (tmp_path / ".cache").exists()


@pytest.mark.parametrize("unsafe", ["symlink", "other-write"])
def test_explicit_mode_preserves_untrusted_config_refusal(tmp_path, unsafe):
    if unsafe == "other-write":
        require_posix_file_modes()
    settings = tmp_path / "profile" / "hooks.json"
    settings.parent.mkdir(mode=0o700)
    target = tmp_path / "target.json"
    target.write_text('{"hooks":{}}')
    if unsafe == "symlink":
        settings.symlink_to(target)
    else:
        settings.write_text(target.read_text())
        settings.chmod(0o666)
    with pytest.raises(OSError):
        installer.install_hook(
            client="codex",
            hook_dir=tmp_path / "scripts",
            settings_path=settings,
            activation_mode="mcp",
        )
    assert target.read_text() == '{"hooks":{}}'


@pytest.mark.parametrize(
    "input_change",
    [
        {"hook_event_name": "TaskNotification"},
        {"prompt": "Check adapter decisions", "type": "task_notification"},
    ],
)
def test_mcp_keeps_task_control_silent(monkeypatch, capsys, input_change):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    data = {
        "prompt": "Check the adapter decisions in our project",
        "session_id": "s",
        **input_change,
    }
    monkeypatch.setattr(retrieve.sys, "stdin", io.StringIO(json.dumps(data)))
    assert retrieve.main() == 0
    assert capsys.readouterr().out == ""


def test_mcp_sends_the_reminder_on_a_short_acknowledgement(monkeypatch, capsys):
    # "thanks" matches the control regex and is not referential, so the old
    # default would have skipped it; the MCP default must not.
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    data = {"prompt": "thanks", "session_id": "s"}
    monkeypatch.setattr(retrieve.sys, "stdin", io.StringIO(json.dumps(data)))
    assert retrieve.main() == 0
    context = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    assert "[Evermatter activation]" in context


@pytest.mark.parametrize(
    "name,value", [("EVERMATTER_RETRIEVE_NUDGE_DISABLE", "1"), ("EVERMATTER_PROMINENCE", "off")]
)
def test_mcp_respects_explicit_silence(monkeypatch, capsys, name, value):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        retrieve.sys, "stdin", io.StringIO(json.dumps({"prompt": "continue", "session_id": "s"}))
    )
    assert retrieve.main() == 0
    assert capsys.readouterr().out == ""


@pytest.mark.skipif(os.name != "nt", reason="only a Windows host writes a Windows command")
def test_windows_command_quotes_shell_metacharacters_without_spaces(tmp_path):
    command = installer._command_windows_for(
        "evermatter_retrieve_nudge.py",
        tmp_path / "scripts&more",
        client="codex",
        hook_home=tmp_path / "profile&more",
        activation_mode="mcp",
    )
    assert f'"{tmp_path / "scripts&more" / "evermatter_retrieve_nudge.py"}"' in command
    assert f'--hook-home "{tmp_path / "profile&more"}"' in command


@pytest.mark.parametrize("mode", ["mcp", "working-set"])
@pytest.mark.parametrize("explicit_home", [True, False])
def test_managed_refresh_preserves_activation_mode_and_profile(tmp_path, mode, explicit_home):
    import sys

    home = tmp_path / "home"
    profile = home / ".claude-work"
    settings = profile / "settings.json"
    installer.install_hook(hook_dir=profile / "hooks", settings_path=settings, activation_mode=mode)
    if not explicit_home:
        config = json.loads(settings.read_text())
        hook = config["hooks"]["UserPromptSubmit"][0]["hooks"][0]
        args = shlex.split(hook["command"])
        position = args.index("--hook-home")
        del args[position:position + 2]
        hook["command"] = shlex.join(args)
        settings.write_text(json.dumps(config))
    report = installer.refresh_wired_profiles(sys.executable, home=home)
    assert report["success"], report
    assert installer.check_hooks(
        clients=("claude",),
        hook_dir=profile / "hooks",
        settings_path=settings,
        activation_mode=mode,
    )["success"]


def test_managed_refresh_preserves_profile_when_config_is_linked(tmp_path):
    import sys

    home = tmp_path / "home"
    profile = home / ".claude-work"
    settings = profile / "settings.json"
    installer.install_hook(
        hook_dir=profile / "hooks", settings_path=settings, activation_mode="mcp"
    )
    target = tmp_path / "dotfiles" / "settings.json"
    target.parent.mkdir(mode=0o700)
    settings.rename(target)
    settings.symlink_to(target)
    assert installer.refresh_wired_profiles(sys.executable, home=home)["success"]
    command = json.loads(target.read_text())["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
    assert shlex.split(command)[shlex.split(command).index("--hook-home") + 1] == str(profile)


def test_managed_refresh_defers_owner_gated_capture(tmp_path):
    import sys

    home = tmp_path / "home"
    profile = home / ".claude-client"
    settings = profile / "settings.json"
    installer.install_hook(
        hook_dir=profile / "hooks", settings_path=settings, activation_mode="mcp"
    )
    config = json.loads(settings.read_text())
    config["hooks"]["Stop"] = [
        {
            "hooks": [
                {
                    "type": "command",
                    "command": f'python "{profile / "hooks" / "client_capture_gate.py"}" --client claude --hook-home "{profile}"',
                }
            ]
        }
    ]
    settings.write_text(json.dumps(config))
    before = settings.read_bytes()
    report = installer.refresh_wired_profiles(sys.executable, home=home)
    assert settings.read_bytes() == before
    assert report["profiles"][0]["skipped"] is True
    assert report["profiles"][0]["reason"] == "owner_managed_capture"
    assert report["skipped_profiles"] == 1 and report["refreshed_profiles"] == 0


def test_managed_refresh_refuses_binding_to_another_profile(tmp_path):
    import sys

    home = tmp_path / "home"
    profile = home / ".claude-work"
    settings = profile / "settings.json"
    installer.install_hook(
        hook_dir=profile / "hooks", settings_path=settings, activation_mode="mcp"
    )
    config = json.loads(settings.read_text())
    entry = config["hooks"]["UserPromptSubmit"][0]["hooks"][0]
    args = shlex.split(entry["command"])
    args[args.index("--hook-home") + 1] = str(tmp_path / "other-profile")
    entry["command"] = shlex.join(args)
    settings.write_text(json.dumps(config))
    before = settings.read_bytes()
    report = installer.refresh_wired_profiles(sys.executable, home=home)
    assert not report["success"]
    assert settings.read_bytes() == before
    assert not (tmp_path / "other-profile").exists()


@pytest.mark.parametrize("shared_home_on_switch", [False, True])
def test_a_mode_switch_prunes_refresh_entries_wired_under_the_previous_names(
    tmp_path, monkeypatch, shared_home_on_switch
):
    profile = tmp_path / "profile"
    settings = profile / "settings.json"
    installer.install_hook(
        hook_dir=profile / "hooks",
        settings_path=settings,
        activation_mode="mcp",
        refresh_bindings=("evermatter",),
    )
    settings.write_text(
        settings.read_text()
        .replace("evermatter_retrieve_nudge", "exomem_retrieve_nudge")
        .replace("evermatter-retrieve-nudge", "exomem-retrieve-nudge")
        .replace("evermatter_continuation_checkpoint", "exomem_continuation_checkpoint")
        .replace("evermatter-continuation-checkpoint", "exomem-continuation-checkpoint")
    )
    if shared_home_on_switch:
        config = json.loads(settings.read_text())
        for groups in config["hooks"].values():
            for group in groups:
                for hook in group["hooks"]:
                    args = shlex.split(hook["command"])
                    if "--refresh-event" in args and "--hook-home" in args:
                        position = args.index("--hook-home")
                        del args[position : position + 2]
                        hook["command"] = shlex.join(args)
        settings.write_text(json.dumps(config))
        monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(tmp_path / "shared"))
    installer.install_hook(
        hook_dir=profile / "hooks",
        settings_path=settings,
        activation_mode="working-set",
    )
    config = json.loads(settings.read_text())
    commands = [
        hook.get("command", "")
        for groups in config["hooks"].values()
        for group in groups
        for hook in group["hooks"]
    ]
    assert not any("--refresh-event" in command for command in commands)
    assert not (profile / "hooks" / retrieve.REFRESH_METADATA_NAME).exists()


def test_repeated_installs_keep_two_named_codex_homes_bound(tmp_path):
    hooks = tmp_path / "shared"
    homes = [tmp_path / "codex-one", tmp_path / "codex-two"]
    for _round in range(2):
        for home in homes:
            settings = home / "hooks.json"
            installer.install_hook(
                client="codex",
                hook_dir=hooks,
                settings_path=settings,
                hook_home=home,
                activation_mode="mcp",
            )
            health = installer.check_hooks(
                clients=("codex",),
                hook_dir=hooks,
                settings_path=settings,
                hook_home=home,
                activation_mode="mcp",
            )
            assert health["success"] and health["clients"][0]["hook_home"] == str(home)


@pytest.mark.parametrize("module", [retrieve, capture])
def test_invalid_runtime_arguments_fail_soft(module):
    assert module.main(["--client", "unknown"]) == 0


@pytest.mark.parametrize("turn", ["why?", "what about the second one?", "なぜ？"])
def test_mcp_activates_short_substantive_followups(monkeypatch, capsys, turn):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    monkeypatch.setenv("EVERMATTER_PROMINENCE", "light")
    monkeypatch.setattr(
        retrieve.sys, "stdin", io.StringIO(json.dumps({"prompt": turn, "session_id": "s"}))
    )
    assert retrieve.main() == 0
    assert "recall_context" in capsys.readouterr().out


@pytest.mark.parametrize("turn", ["why?", "continue"])
def test_mcp_keeps_explicit_length_floor(monkeypatch, capsys, turn):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    monkeypatch.setenv("EVERMATTER_RETRIEVE_NUDGE_MIN_CHARS", "80")
    monkeypatch.setattr(
        retrieve.sys, "stdin", io.StringIO(json.dumps({"prompt": turn, "session_id": "s"}))
    )
    assert retrieve.main() == 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("unsafe", ['quote"', "%EXPAND%", "!EXPAND!", "newline\n"])
def test_native_windows_refuses_unrepresentable_binding_before_writes(
    monkeypatch, tmp_path, unsafe
):
    from types import SimpleNamespace

    monkeypatch.setattr(installer, "os", SimpleNamespace(name="nt", environ=os.environ))
    hooks, home = tmp_path / "scripts", tmp_path / unsafe
    with pytest.raises(ValueError, match="Windows cmd.exe"):
        installer.install_hook(
            client="codex", hook_dir=hooks, settings_path=home / "hooks.json", activation_mode="mcp"
        )
    assert not hooks.exists() and not home.exists()


@pytest.mark.parametrize("module,kind", [(retrieve, "retrieve"), (capture, "capture")])
def test_hook_logs_do_not_persist_turn_content(monkeypatch, tmp_path, module, kind):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    home = tmp_path / "state"
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(home))
    private = "API_KEY=synthetic-hook-secret; private conversation content"
    old = os.umask(0o022)
    try:
        module._log(private)
    finally:
        os.umask(old)
    log = home / f"evermatter-{kind}-nudge.log"
    assert private not in log.read_text()
    assert "synthetic-hook-secret" not in log.read_text()
    if os.name != "nt":
        assert log.stat().st_mode & 0o777 == 0o600
        assert home.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize(
    "unsafe", ["writable-home", "writable-cache", "linked-cache", "linked-marker"]
)
def test_installer_refuses_unsafe_selected_state_before_deployment(monkeypatch, tmp_path, unsafe):
    require_posix_file_modes()
    home, scripts, settings = (
        tmp_path / "state",
        tmp_path / "scripts",
        tmp_path / "config" / "hooks.json",
    )
    home.mkdir(mode=0o700)
    target = tmp_path / "target"
    target.write_text("synthetic-target-unchanged")
    cache = home / ".cache"
    if unsafe == "writable-home":
        home.chmod(0o777)
    elif unsafe == "writable-cache":
        cache.mkdir(mode=0o700)
        cache.chmod(0o777)
    elif unsafe == "linked-cache":
        cache.symlink_to(tmp_path, target_is_directory=True)
    else:
        state = cache / "evermatter-nudge"
        state.mkdir(parents=True, mode=0o700)
        (state / "pending-restart").symlink_to(target)
    with pytest.raises(OSError):
        installer.install_hook(
            client="codex",
            hook_dir=scripts,
            settings_path=settings,
            hook_home=home,
            activation_mode="mcp",
        )
    assert not scripts.exists() and not settings.exists()
    assert target.read_text() == "synthetic-target-unchanged"


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
@pytest.mark.parametrize(
    "writer",
    ["retrieve-log", "capture-log", "retrieve-stamp", "capture-stamp", "episode", "restart"],
)
def test_nudge_writers_refuse_redirected_state(monkeypatch, tmp_path, writer, link):
    home = tmp_path / "state"
    state = home / ".cache" / "evermatter-nudge"
    state.mkdir(parents=True, mode=0o700)
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(home))
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    target = tmp_path / "target"
    target.write_text("synthetic-target-unchanged")
    paths = {
        "retrieve-log": home / "evermatter-retrieve-nudge.log",
        "capture-log": home / "evermatter-capture-nudge.log",
        "retrieve-stamp": state / "retrieve_s",
        "capture-stamp": state / "s",
        "episode": state / "episode_s",
        "restart": state / "pending-restart",
    }
    path = paths[writer]
    if link == "symlink":
        path.symlink_to(target)
    else:
        os.link(target, path)
    if writer == "retrieve-log":
        retrieve._log("synthetic-private-content", "mcp", 0)
    elif writer == "capture-log":
        capture._log("synthetic-private-content")
    elif writer == "retrieve-stamp":
        retrieve._touch(path)
    elif writer == "capture-stamp":
        capture._touch(path)
    elif writer == "episode":
        capture._write_episode_state(path, capture._EPISODE_STATE_DEFAULT)
    else:
        installer._mark_restart_pending(home / "hooks")
    assert target.read_text() == "synthetic-target-unchanged"


def test_fresh_mcp_codex_capture_checks_live_capabilities_without_restart_wait(
    monkeypatch, tmp_path
):
    home, scripts, settings = (
        tmp_path / "state",
        tmp_path / "scripts",
        tmp_path / "config" / "hooks.json",
    )
    report = installer.install_hook(
        client="codex",
        hook_dir=scripts,
        settings_path=settings,
        hook_home=home,
        activation_mode="mcp",
    )
    marker = home / ".cache" / "evermatter-nudge" / "pending-restart"
    assert not marker.exists()
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("old-marker")
    transcript = tmp_path / "turn.jsonl"
    transcript.write_text(
        json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": "c1",
                    "input": 'text(await tools.exec_command({cmd:"git push"}));',
                },
            }
        )
        + "\n"
        + json.dumps(
            {
                "type": "response_item",
                "payload": {
                    "type": "custom_tool_call_output",
                    "call_id": "c1",
                    "output": '{"exit_code":0,"output":"done"}',
                },
            }
        )
    )
    stop = next(item for item in report["installed"] if item["event"] == "Stop")
    result = subprocess.run(
        stop["commandWindows"] if os.name == "nt" else stop["command"],
        shell=True,
        input=json.dumps(
            {
                "hook_event_name": "Stop",
                "session_id": "s",
                "transcript_path": str(transcript),
                "last_assistant_message": "We settled the adapter contract and its follow-up. "
                * 12,
            }
        ),
        capture_output=True,
        text=True,
        env=dict(os.environ),
        check=True,
    )
    reason = json.loads(result.stdout)["reason"]
    assert "read_instructions first" in reason and "cannot capture" in reason
    assert "not connected" in reason
    assert marker.read_text() == "old-marker"


def test_mcp_installer_preflight_does_not_create_bound_owner_state(tmp_path):
    home = tmp_path / "owner-state"
    stage = tmp_path / "stage"
    installer.install_hook(
        client="codex",
        hook_dir=stage / "hooks",
        settings_path=stage / "hooks.json",
        hook_home=home,
        activation_mode="mcp",
    )
    assert not home.exists()


@pytest.mark.parametrize("mode", [None, "working-set"])
def test_non_mcp_installs_keep_restart_gate(tmp_path, monkeypatch, mode):
    home = tmp_path / "state"
    installer.install_hook(
        client="codex",
        hook_dir=home / "hooks",
        settings_path=home / "hooks.json",
        activation_mode=mode,
    )
    marker = home / ".cache" / "evermatter-nudge" / "pending-restart"
    assert marker.exists()
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(home))
    if mode:
        monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", mode)
    assert capture._restart_pending([])


@pytest.mark.parametrize("reason", [capture.REMINDER_SHORT, capture.EPISODE_ASK, capture.COVERAGE_ASK])
def test_all_mcp_capture_reasons_guard_live_capabilities(monkeypatch, capsys, reason):
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    monkeypatch.setattr(capture, "_episode_ask", lambda *args, **kwargs: reason)
    monkeypatch.setattr(
        capture.sys,
        "stdin",
        io.StringIO(
            json.dumps(
                {
                    "session_id": "s",
                    "last_assistant_message": "A substantive conclusion. " * 30,
                }
            )
        ),
    )
    assert capture.main() == 0
    output = json.loads(capsys.readouterr().out)["reason"]
    assert "read_instructions first" in output and "not connected" in output
    assert "cannot capture" in output
    assert reason in output


@pytest.mark.parametrize("module", [retrieve, capture])
@pytest.mark.parametrize("unsafe", ["writable-home", "writable-cache", "linked-cache"])
def test_runtime_writers_refuse_unsafe_state_chain(monkeypatch, tmp_path, module, unsafe):
    require_posix_file_modes()
    home, target = tmp_path / "state", tmp_path / "target"
    home.mkdir(mode=0o700)
    target.mkdir(mode=0o700)
    cache = home / ".cache"
    if unsafe == "writable-home":
        home.chmod(0o777)
    elif unsafe == "writable-cache":
        cache.mkdir(mode=0o700)
        cache.chmod(0o777)
    else:
        cache.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(home))
    module._touch(cache / "evermatter-nudge" / "s")
    assert not (cache / "evermatter-nudge").exists()


def test_log_metadata_does_not_accept_arbitrary_lane_content(monkeypatch, tmp_path):
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(tmp_path))
    retrieve._log("private turn", "synthetic-secret-lane\n", 2)
    row = (tmp_path / "evermatter-retrieve-nudge.log").read_text()
    assert "synthetic-secret" not in row and "private turn" not in row
    assert "lane=unknown hits=2" in row


def test_explicit_health_reports_unsafe_selected_state_home(tmp_path):
    require_posix_file_modes()
    home, stage = tmp_path / "state", tmp_path / "stage"
    installer.install_hook(
        client="codex",
        hook_dir=stage / "hooks",
        settings_path=stage / "hooks.json",
        hook_home=home,
        activation_mode="mcp",
    )
    home.mkdir(mode=0o700)
    home.chmod(0o777)
    report = installer.check_hooks(
        clients=("codex",),
        hook_dir=stage / "hooks",
        settings_path=stage / "hooks.json",
        hook_home=home,
        activation_mode="mcp",
    )
    assert not report["success"]
    row = next(row for row in report["clients"][0]["checks"] if row["id"] == "state.home")
    assert row["status"] == "fail" and "writable" in row["message"]


@pytest.mark.parametrize(
    "unsafe", ["writable-ancestor", "linked-ancestor", "writable-token", "hardlinked-token"]
)
@pytest.mark.parametrize("operation", ["read", "write", "clear"])
def test_activation_tokens_refuse_unsafe_state_chain(monkeypatch, tmp_path, unsafe, operation):
    require_posix_file_modes()
    home = tmp_path / "state"
    path = retrieve.activation_token_path(home, "codex", "s")
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_text("synthetic-planted-token")
    path.chmod(0o600)
    ancestor = home / ".cache" / "evermatter-continuation"
    if unsafe == "writable-ancestor":
        ancestor.chmod(0o777)
    elif unsafe == "linked-ancestor":
        moved = tmp_path / "redirect"
        ancestor.rename(moved)
        ancestor.symlink_to(moved, target_is_directory=True)
    elif unsafe == "writable-token":
        path.chmod(0o660)
    else:
        os.link(path, tmp_path / "linked-token")
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(home))
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "codex")
    if operation == "read":
        assert retrieve._read_activation_token("s") == ""
    elif operation == "write":
        retrieve._write_activation_token("s", "replacement-token")
        assert path.read_text() == "synthetic-planted-token"
    else:
        continuation._clear_activation_token(home, "codex", "s")
        assert path.read_text() == "synthetic-planted-token"


@pytest.mark.parametrize("unsafe", ["writable", "linked"])
def test_installer_preflights_existing_continuation_chain_without_writes(tmp_path, unsafe):
    require_posix_file_modes()
    home, stage = tmp_path / "state", tmp_path / "stage"
    root = home / ".cache" / "evermatter-continuation" / "codex"
    root.mkdir(parents=True, mode=0o700)
    if unsafe == "writable":
        root.chmod(0o777)
    else:
        moved = tmp_path / "redirect"
        root.rename(moved)
        root.symlink_to(moved, target_is_directory=True)
    with pytest.raises(OSError):
        installer.install_hook(
            client="codex",
            hook_dir=stage / "hooks",
            settings_path=stage / "hooks.json",
            hook_home=home,
            activation_mode="working-set",
        )
    assert not stage.exists()


def test_activation_token_reader_refuses_group_readable_anchor_binding(monkeypatch, tmp_path):
    require_posix_file_modes()
    path = retrieve.activation_token_path(tmp_path, "codex", "s")
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_text("synthetic-private-anchor-token")
    path.chmod(0o640)
    monkeypatch.setenv("EVERMATTER_HOOK_HOME", str(tmp_path))
    monkeypatch.setenv("EVERMATTER_HOOK_CLIENT", "codex")
    assert retrieve._read_activation_token("s") == ""


@pytest.mark.parametrize("level,has_repo_task", [("light", False), ("balanced", True)])
def test_repository_task_sentence_follows_the_level(monkeypatch, capsys, level, has_repo_task):
    """Catches a later edit that folds the sentence back into the shared text.

    The copy-sync tests stay green once the copies are regenerated, so only this
    pins `light` to the advice sentence without the repository-task sentence.
    """
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "mcp")
    monkeypatch.setenv("EVERMATTER_PROMINENCE", level)
    monkeypatch.setattr(
        retrieve.sys,
        "stdin",
        io.StringIO(json.dumps({"prompt": "prepare a release of this repository", "session_id": "s"})),
    )
    assert retrieve.main() == 0
    out = capsys.readouterr().out
    assert "Advice on the user's own case needs that recall" in out
    assert ("A task in the user's own repository or project" in out) is has_repo_task


FETCH_ENTRIES = [
    ("SessionStart", "--session-start"), ("SessionStart", "--session-profile"), ("PostToolUse", "--repository-switch"),
]
# Codex has no `if` filter, so a repository-switch entry would start an interpreter after every tool call.
FETCH_CLIENTS = {
    "--session-start": ("claude", "codex"), "--session-profile": ("claude", "codex"), "--repository-switch": ("claude",),
}


def _fetch_entries(settings: Path, event: str, flag: str) -> list[tuple[dict, dict]]:
    groups = json.loads(settings.read_text(encoding="utf-8"))["hooks"].get(event, [])
    return [(group, hook) for group in groups for hook in group["hooks"] if flag in hook["command"].split()]


@pytest.mark.parametrize("bindings", [None, ("evermatter",)], ids=["plain", "with-checkpoints"])
def test_claude_gets_one_of_each_fetch_beside_the_other_entries_on_its_event(tmp_path, bindings):
    """Retrieve entries on one event replaced each other by script name; reinstalling must keep one of each."""
    settings, hooks = tmp_path / "profile" / "settings.json", tmp_path / "hooks"
    for _ in range(2):
        installer.install_hook(
            hook_dir=hooks, settings_path=settings, client="claude", activation_mode="mcp", refresh_bindings=bindings,
        )

    (start,), (profile,), (switch,) = (_fetch_entries(settings, *entry) for entry in FETCH_ENTRIES)
    for group, entry in (start, profile):
        assert "matcher" not in group and entry["timeout"] == 10
    # Without the filter the hook starts an interpreter after every tool call.
    assert switch[0]["matcher"] == "Bash" and switch[1]["if"] == "Bash(cd *)"
    assert "compact|resume" in [g.get("matcher") for g in json.loads(settings.read_text())["hooks"]["SessionStart"]]
    assert len(_fetch_entries(settings, "PostToolUse", "--refresh-event")) == (1 if bindings else 0)
    assert installer.check_hooks(
        clients=("claude",), hook_dir=hooks, settings_path=settings, activation_mode="mcp"
    )["success"]


def test_codex_gets_both_session_start_entries_once_and_no_repository_switch(tmp_path):
    settings, hooks = tmp_path / "profile" / "settings.json", tmp_path / "hooks"
    for _ in range(2):
        installer.install_hook(hook_dir=hooks, settings_path=settings, client="codex", activation_mode="mcp")

    for flag in ("--session-start", "--session-profile"):
        ((group, entry),) = _fetch_entries(settings, "SessionStart", flag)
        assert "matcher" not in group and entry["timeout"] == 10
    assert _fetch_entries(settings, "PostToolUse", "--repository-switch") == []
    assert installer.check_hooks(
        clients=("codex",), hook_dir=hooks, settings_path=settings, activation_mode="mcp"
    )["success"]


@pytest.mark.parametrize(
    "event,flag,client", [(event, flag, client) for event, flag in FETCH_ENTRIES for client in FETCH_CLIENTS[flag]]
)
def test_another_mode_removes_a_fetch_entry(tmp_path, event, flag, client):
    """Its command names native activation, so a leftover entry would keep fetching after a switch."""
    settings, hooks = tmp_path / "profile" / "settings.json", tmp_path / "hooks"
    installer.install_hook(hook_dir=hooks, settings_path=settings, client=client, activation_mode="mcp")
    assert _fetch_entries(settings, event, flag)

    installer.install_hook(hook_dir=hooks, settings_path=settings, client=client, activation_mode="working-set")

    assert _fetch_entries(settings, event, flag) == []


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_the_hook_check_names_a_missing_profile_entry(tmp_path, client):
    """An installation from before the entry must read as incomplete, or its sessions stay without the whole profile."""
    settings, hooks = tmp_path / "profile" / "settings.json", tmp_path / "hooks"
    installer.install_hook(hook_dir=hooks, settings_path=settings, client=client, activation_mode="mcp")
    data = json.loads(settings.read_text(encoding="utf-8"))
    groups = data["hooks"]["SessionStart"]
    data["hooks"]["SessionStart"] = [
        group for group in groups if not any("--session-profile" in hook["command"] for hook in group["hooks"])
    ]
    assert len(data["hooks"]["SessionStart"]) == len(groups) - 1
    settings.write_text(json.dumps(data), encoding="utf-8")

    report = installer.check_hooks(clients=(client,), hook_dir=hooks, settings_path=settings, activation_mode="mcp")

    assert report["success"] is False and "config.SessionStart.session_profile" in json.dumps(report)


def test_no_plugin_edition_registers_the_profile_entry():
    """A plugin's hooks have no route to a service, or make no recall before the person switches that on."""
    plugins = Path(__file__).resolve().parents[1] / "plugins"
    manifests = [path for path in plugins.rglob("*.json") if "hooks" in path.read_text(encoding="utf-8")]

    assert manifests and not [path for path in manifests if "--session-profile" in path.read_text(encoding="utf-8")]


@pytest.mark.parametrize("flag", ["--session-start", "--session-profile"])
def test_a_session_start_entry_outlasts_its_own_budget(tmp_path, flag):
    """A hook entry timed out before the fetch's own budget would end the call with no answer either way."""
    settings, hooks = tmp_path / "profile" / "settings.json", tmp_path / "hooks"
    installer.install_hook(hook_dir=hooks, settings_path=settings, client="claude", activation_mode="mcp")

    ((_, start),) = _fetch_entries(settings, "SessionStart", flag)
    assert start["timeout"] > retrieve.SESSION_START_BUDGET_SECONDS
    assert installer.check_hooks(
        clients=("claude",), hook_dir=hooks, settings_path=settings, activation_mode="mcp"
    )["success"]
