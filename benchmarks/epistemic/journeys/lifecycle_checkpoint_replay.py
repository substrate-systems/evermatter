"""Real-client replay for lifecycle checkpoints (close-memory-loop task 6.26).

Each case in ``lifecycle_checkpoints/cases.yaml`` runs one human turn in a fresh Claude Code session
(``claude -p``) against its own synthetic vault, once per arm:

- ``controller``: the native hooks installed with an explicit checkpoint binding for the ``exomem`` server;
- ``baseline``: the same install without the binding, the configuration a user gets by default.

A case with ``resume_turn`` replays that turn in the same session with ``--resume``, the only way a
headless client restores a continuation. Every other case stays one process, because the host keeps
one prompt correlation per process and a second message in the same process would share the first's
per-turn bounds.

Every hook command is wrapped by this module's ``tap`` entry point, which records the hook's raw native
input, its output and its byte count beside the stream, so the trace shows what the agent was told.

**Account.** The child runs under ``--launch`` (the command that starts Claude Code with its subscription
token on this machine) and ``CLAUDE_CONFIG_DIR``. The run aborts when a session reports an API key source.

**Faults.** A run is ``blocked`` and never scored when the session exits non-zero or times out, a hook
exits non-zero, the memory server did not connect, the session reports an API key, the model differs
from ``--model``, the client version differs from the first run's, or the result is not a success. The
controller's own exhaustion deny is an expected event, not a fault.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import uuid
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from membench.outcome import billing
from membench.trackc.natural_prompt_driver import write_mcp_config

from .f27_replay import actor_surface_flags, environment_floor
from .f33_referent_replay import _lines, tool_calls

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[2]
CASES = HERE / "lifecycle_checkpoints" / "cases.yaml"
TAP = HERE / "lifecycle_checkpoints" / "tap.py"
ARMS = ("controller", "baseline")
SERVER = "exomem"
MODEL = "claude-sonnet-5-5"
TOOLS = "Read,Bash,Skill,Glob,Grep"
MAX_TURNS = 30
SESSION_TIMEOUT_SECONDS = 900
#: Variables that would point the hooks or the server at another vault, or mark a nested session.
STRIPPED_PREFIXES = ("EVERMATTER_", "EXOMEM_", "KB_MCP_")


RETRIEVAL_PROFILE_PINS = (
    "EVERMATTER_LEXICAL_BACKEND",
    "EVERMATTER_DISABLE_WARMUP",
    "EVERMATTER_DISABLE_CORPUS_CACHE",
    "EVERMATTER_DISABLE_RELEVANCE_CHECK",
    "EVERMATTER_DISABLE_RANKING_CONFIG",
)
# The recorder dates an episode by the clock, so a case's past session gets its own time through that clock alone.
SEED_EPISODE = """
import asyncio, datetime, json, os, sys, types
from pathlib import Path
from fastmcp import Client
from evermatter import episode_memory, layout, server
when = datetime.datetime.fromisoformat(sys.argv[1])
class Clock(datetime.datetime):
    @classmethod
    def now(cls, tz=None):
        return when if tz is None else when.astimezone(tz)
episode_memory.dt = types.SimpleNamespace(**{**vars(datetime), "datetime": Clock})
layout.bind(Path(os.environ["EVERMATTER_VAULT_PATH"]))
server.load_dotenv = lambda *a, **k: None
async def main():
    async with Client(server.build_server(require_auth=False)) as client:
        result = await client.call_tool("save_episode", json.loads(sys.argv[2]))
        if result.is_error:
            raise SystemExit(str(result.content))
asyncio.run(main())
"""
WARM_INDEXES = """
import os
from pathlib import Path
from evermatter import context_catalogue, epistemic_graph, layout, lexstore, working_set_index
root = Path(os.environ["EVERMATTER_VAULT_PATH"])
layout.bind(root)
epistemic_graph.EpistemicGraphIndex(root).rebuild_all()
working_set_index.WorkingSetIndex(root).rebuild()
catalogue = context_catalogue.ContextCatalogue(root)
catalogue.rebuild()
catalogue.close()
lexstore.ensure_fresh(root)
"""


def load_cases(path: Path = CASES) -> list[dict[str, Any]]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))["cases"]


def file_digest(path: Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _pins(run: Path, *, embeddings: bool = False) -> dict[str, str]:
    pins = {
        "EVERMATTER_VAULT_PATH": str(run / "vault"),
        "EVERMATTER_CONFIG_PATH": str(run / "exomem-config.json"),
        "EVERMATTER_WRITER_LEASE_STATE_DIR": str(run / "leases"),
        "EVERMATTER_LOG_DIR": str(run / "logs"),
        "EVERMATTER_STATE_ROOT": str(run / "state"),
        "EVERMATTER_DISABLE_EMBEDDINGS": "1",
        "EVERMATTER_DISABLE_MEDIA_EXTRACTION": "1",
        # The discard port: no service listens, so a hook's REST attempt fails at once and never
        # reaches a service outside this run.
        "EVERMATTER_REST_PORT": "9",
        "XDG_STATE_HOME": str(run / "xdg-state"),
    }
    if embeddings:
        # Semantic search as a real install serves it, from the local model cache only.
        del pins["EVERMATTER_DISABLE_EMBEDDINGS"]
        pins["HF_HUB_OFFLINE"] = "1"
    return pins


def _python_env(pins: Mapping[str, str]) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(STRIPPED_PREFIXES)}
    return {**env, **pins}


def prepare(case: Mapping[str, Any], arm: str, run: Path, *, embeddings: bool = False) -> dict[str, Any]:
    """Lay down the vault, the working folder, the MCP config, the hooks and the skills-only plugin."""
    if arm not in case["arms"]:
        raise ValueError(f"case {case['id']} does not run in arm {arm}")
    run.mkdir(parents=True, exist_ok=False)
    pins = _pins(run, embeddings=embeddings)
    env = _python_env(pins)
    python = sys.executable
    subprocess.run(
        [python, "-c", "import sys; from pathlib import Path; from evermatter.init import init_vault; "
         "init_vault(Path(sys.argv[1]))", pins["EVERMATTER_VAULT_PATH"]],
        check=True, capture_output=True, env=env,
    )
    for relative, text in (case.get("vault") or {}).items():
        target = run / "vault" / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    work = run / "work"
    work.mkdir()
    for relative, text in (case.get("files") or {}).items():
        target = work / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    for seeded in case.get("episodes") or ():
        subprocess.run(
            [python, "-c", SEED_EPISODE, seeded["recorded"], json.dumps(seeded["save"])],
            check=True, capture_output=True, env=env, timeout=600,
        )
    # The cases measure an agent against memory as a running install serves it, so every index it reads is built
    # before the client starts: a cold first call would leave the keyword lane and the link graph empty in both arms.
    subprocess.run([python, "-c", WARM_INDEXES], check=True, capture_output=True, env=env, timeout=600)

    write_mcp_config(run / "mcp.json", vault=run / "vault", workdir=run, python_executable=python)
    config = json.loads((run / "mcp.json").read_text(encoding="utf-8"))
    server_env = config["mcpServers"][SERVER]["env"]
    # The shared MCP config pins MemoryBench's deterministic lexical profile; its backend cannot serve recall's
    # keyword lane, and the others change what recall ranks. A real install sets none of them.
    for name in RETRIEVAL_PROFILE_PINS:
        server_env.pop(name, None)
    server_env.update(pins)
    (run / "mcp.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")

    install = [python, "-m", "evermatter", "install-hook", "--client", "claude", "--activation-mode", "mcp",
               "--hook-home", str(run / "hook-home"), "--hook-dir", str(run / "hooks"),
               "--settings", str(run / "settings.native.json"), "--json"]
    if arm == "controller":
        install += ["--refresh-mcp-binding", SERVER]
        if case.get("max_operations"):
            install += ["--refresh-max-operations", str(case["max_operations"])]
    subprocess.run(install, check=True, capture_output=True, env=env)
    settings = json.loads((run / "settings.native.json").read_text(encoding="utf-8"))
    tap = f"{shlex.quote(python)} {shlex.quote(str(TAP))} {shlex.quote(str(run / 'hooks.jsonl'))} --"
    for groups in settings["hooks"].values():
        for group in groups:
            for hook in group["hooks"]:
                hook["command"] = f"{tap} {shlex.quote(hook['command'])}"
    (run / "settings.json").write_text(json.dumps(settings, indent=2) + "\n", encoding="utf-8")

    # Skills only: the shipped plugin's hooks would run beside the installed ones.
    plugin = run / "plugin"
    (plugin / ".claude-plugin").mkdir(parents=True)
    (plugin / ".claude-plugin" / "plugin.json").write_text(json.dumps({"name": "evermatter-skills", "version": "0.0.0"}))
    shutil.copytree(REPO_ROOT / "plugins" / "claude-code" / "skills", plugin / "skills")
    return {"pins": pins, "work": work, "plugin": plugin}


def child_env(pins: Mapping[str, str], profile: Path) -> dict[str, str]:
    floor, _removed = environment_floor(os.environ)
    env = billing.claude_session_env({k: v for k, v in floor.items() if not k.startswith(STRIPPED_PREFIXES)})
    env.update(pins)
    env.update(
        {
            "CLAUDE_CONFIG_DIR": str(profile),
            "DISABLE_AUTOUPDATER": "1",
            "MCP_TIMEOUT": "90000",
            "PYTHONDONTWRITEBYTECODE": "1",
            "EVERMATTER_CAPTURE_NUDGE_HEADLESS": "1",  # the runs stand for a person's session
            # The hooks find the CLI of this checkout, never an installed release.
            "PATH": f"{Path(sys.executable).parent}{os.pathsep}{floor.get('PATH', '')}",
        }
    )
    return env


def argv_for(launch: Sequence[str], run: Path, prepared: Mapping[str, Any], *, model: str, session: str,
             resume: bool) -> list[str]:
    flags = actor_surface_flags(
        mcp_config=run / "mcp.json",
        allowed_tools=f"{TOOLS},mcp__{SERVER}__*",
        tools=TOOLS,
        plugin_dir=prepared["plugin"],
    )
    return [*launch, "-p", *flags, "--settings", str(run / "settings.json"), "--output-format", "stream-json",
            "--verbose", "--model", model, "--max-turns", str(MAX_TURNS),
            *(["--resume", session] if resume else ["--session-id", session])]


def run_case(case: Mapping[str, Any], arm: str, run: Path, *, launch: Sequence[str], profile: Path,
             model: str = MODEL, embeddings: bool = False) -> dict[str, Any]:
    prepared = prepare(case, arm, run, embeddings=embeddings)
    env = child_env(prepared["pins"], profile)
    session = str(uuid.uuid4())
    turns = [("turn", case["turn"], False)]
    if case.get("resume_turn"):
        turns.append(("resume_turn", case["resume_turn"], True))
    for name, text, resume in turns:
        try:
            proc = subprocess.run(
                argv_for(launch, run, prepared, model=model, session=session, resume=resume),
                cwd=prepared["work"], env=env, input=text, capture_output=True, text=True,
                timeout=SESSION_TIMEOUT_SECONDS,
            )
            stdout, stderr, code = proc.stdout, proc.stderr, str(proc.returncode)
        except subprocess.TimeoutExpired as expired:
            stdout, stderr, code = _text(expired.stdout), _text(expired.stderr), "timeout"
        (run / f"stream-{name}.jsonl").write_text(stdout, encoding="utf-8")
        (run / f"stderr-{name}.txt").write_text(stderr[-20000:], encoding="utf-8")
        (run / f"exit-{name}.txt").write_text(code, encoding="utf-8")
    record = classify(run, case=case, arm=arm, model=model)
    (run / "record.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    return record


# --------------------------------------------------------------------------------------------------
# Classification: what the agent did and what it was told, read from the stream and the tap.
# --------------------------------------------------------------------------------------------------


def _text(value: bytes | str | None) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else value or ""


def hook_events(path: Path) -> list[dict[str, Any]]:
    """One row per hook invocation: event, which entry ran, the controller status, the bytes injected."""
    rows = []
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        tapped = json.loads(line)
        native = tapped["stdin"] if isinstance(tapped["stdin"], dict) else {}
        status, context, decision = None, "", None
        try:
            output = json.loads(tapped["stdout"])["hookSpecificOutput"]
            context = output.get("additionalContext", "")
            decision = output.get("permissionDecision")
            status = json.loads(context.split("\n", 1)[0]).get("status")
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        rows.append(
            {
                "event": native.get("hook_event_name"),
                "refresh": "--refresh-event" in tapped["command"],
                "tool": native.get("tool_name"),
                "tool_use_id": native.get("tool_use_id"),
                "prompt_id": native.get("prompt_id"),
                "source": native.get("source"),
                "status": status,
                "decision": decision,
                "injected_bytes": len(context.encode("utf-8")),
                "exit": tapped["exit"],
            }
        )
    return rows


def _final_answer(stdout: str) -> str:
    texts = [
        block.get("text", "")
        for payload in _lines(stdout)
        if payload.get("type") == "assistant"
        for block in (payload.get("message") or {}).get("content", [])
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return texts[-1] if texts else ""


def session_fault(stdout: str, exit_code: str, model: str) -> str | None:
    if exit_code.strip() != "0":
        return f"exit {exit_code.strip()}"
    inits = [p for p in _lines(stdout) if p.get("type") == "system" and p.get("subtype") == "init"]
    if not inits:
        return "no init line"
    init = inits[0]
    if billing.of_key_source(init.get("apiKeySource")) != "subscription":
        return f"credential source {init.get('apiKeySource')!r} is not the subscription"
    if init.get("model") != model:
        return f"model {init.get('model')!r} is not {model!r}"
    servers = {s.get("name"): s.get("status") for s in init.get("mcp_servers", [])}
    if servers.get(SERVER) != "connected":
        return f"memory server {servers.get(SERVER)!r}"
    results = [p for p in _lines(stdout) if p.get("type") == "result"]
    if not results or results[-1].get("subtype") != "success":
        return f"result {results[-1].get('subtype') if results else None!r}"
    return None


def classify(run: Path, *, case: Mapping[str, Any], arm: str, model: str) -> dict[str, Any]:
    sessions = {}
    fault = None
    version = None
    for stream in sorted(run.glob("stream-*.jsonl")):
        name = stream.stem.removeprefix("stream-")
        stdout = stream.read_text(encoding="utf-8")
        fault = fault or session_fault(stdout, (run / f"exit-{name}.txt").read_text(), model)
        init = next((p for p in _lines(stdout) if p.get("subtype") == "init"), {})
        if version is None:
            version = init.get("claude_code_version")
        elif init.get("claude_code_version") != version:
            fault = fault or "client version changed between sessions"
        sessions[name] = {
            "client_version": init.get("claude_code_version"),
            "plugins": sorted(p.get("name") for p in init.get("plugins", [])),
            "tool_calls": [
                {"name": c["name"], "input": c["input"], "is_error": c["is_error"]} for c in tool_calls(stdout)
            ],
            "answer": _final_answer(stdout),
        }
    events = hook_events(run / "hooks.jsonl")
    crashed = [e["event"] for e in events if e["exit"] != 0]
    fault = fault or (f"hook exited non-zero on {', '.join(sorted(set(map(str, crashed))))}" if crashed else None)
    return {
        "case": case["id"],
        "clause": case["clause"],
        "arm": arm,
        "model": model,
        "status": "blocked" if fault else "ran",
        "fault": fault,
        "sessions": sessions,
        "hooks": events,
        "summary": summarize(sessions, events),
    }


def summarize(sessions: Mapping[str, Any], events: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Counts a reader checks first; the run files hold everything they are counted from."""
    memory = [
        call for session in sessions.values() for call in session["tool_calls"]
        if call["name"].startswith(f"mcp__{SERVER}__")
    ]
    events = list(events)
    tool_events = [e for e in events if e["event"] in {"PreToolUse", "PostToolUse", "PostToolUseFailure"}]
    return {
        "memory_calls": [call["name"].removeprefix(f"mcp__{SERVER}__") for call in memory],
        "task_refreshes": sum(
            1 for call in memory if isinstance(call["input"], dict) and call["input"].get("trigger") == "task_refresh"
        ),
        "controller_calls": sum(
            1 for session in sessions.values() for call in session["tool_calls"]
            if call["name"] == "Bash" and "--refresh" in json.dumps(call["input"])
        ),
        "statuses": sorted({e["status"] for e in events if e["status"]}),
        "denials": sum(1 for e in events if e["decision"] == "deny"),
        "tool_event_bytes": sum(e["injected_bytes"] for e in tool_events),
        "tool_events": len(tool_events),
        "prompt_bytes": sum(e["injected_bytes"] for e in events if e["event"] == "UserPromptSubmit"),
    }


# --------------------------------------------------------------------------------------------------
# Entry points.
# --------------------------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--out", type=Path, required=True, help="a new folder for this run's files")
    parser.add_argument("--profile", type=Path, required=True, help="the CLAUDE_CONFIG_DIR of a subscription")
    parser.add_argument("--launch", default="claude", help="command that starts Claude Code with its login")
    parser.add_argument("--case", action="append", help="case ids to run (default: all)")
    parser.add_argument("--arm", action="append", choices=ARMS, help="arms to run (default: each case's arms)")
    parser.add_argument("--keys", type=Path, help="the answer keys; their digest is recorded before any run")
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--embeddings", action="store_true", help="serve semantic search from the local model cache")
    args = parser.parse_args(argv)
    args.out.mkdir(parents=True, exist_ok=False)
    cases = [c for c in load_cases() if not args.case or c["id"] in args.case]
    manifest = {
        "cases_sha256": file_digest(CASES),
        "keys_sha256": file_digest(args.keys) if args.keys else None,
        "model": args.model,
        "embeddings": args.embeddings,
        "launch": shlex.split(args.launch)[-1:],
        "runs": [],
    }
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    first_version = None
    for case in cases:
        for arm in [a for a in (args.arm or ARMS) if a in case["arms"]]:
            record = run_case(case, arm, args.out / f"{case['id']}-{arm}", launch=shlex.split(args.launch),
                              profile=args.profile, model=args.model, embeddings=args.embeddings)
            versions = {s["client_version"] for s in record["sessions"].values() if s["client_version"]}
            first_version = first_version or next(iter(versions), None)
            if not record["fault"] and versions - {first_version}:
                record.update(status="blocked", fault=f"client version {sorted(versions)} is not {first_version}")
                record_path = args.out / f"{case['id']}-{arm}" / "record.json"
                record_path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
            manifest["runs"].append({k: record[k] for k in ("case", "arm", "status", "fault", "summary")})
            (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
            print(json.dumps({k: record[k] for k in ("case", "arm", "status", "fault")}), flush=True)
            if (record["fault"] or "").startswith("credential source"):
                # Every later session would bill the same key and could never be scored.
                print("aborted: a session ran on an API key, not the subscription", file=sys.stderr)
                return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
