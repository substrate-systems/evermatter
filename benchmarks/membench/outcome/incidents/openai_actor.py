"""The OpenAI actor: an Agents SDK agent on the arm's own Exomem server (stdio, or loopback HTTP), with no hooks.

It is the client class of a chat client that has MCP tools and the skill text but no hook surface, which is
where an incident can happen that the Claude Code plugin's hooks would have prevented. The agent's instructions
are the arm's Exomem skill files (the replay suite's, from the arm's scaffold) followed by the arm's server
instructions, and nothing is injected before the turn. With ``skills=False`` (the ``openai-mcp`` client) the
skill files are left out: a chat client that loads no skills of its own and sees only what the MCP server serves,
plus what a case adds as the client's own (custom instructions, saved memories). The server is the arm's own (``isolation.mcp_server``) on
the unit's own vault, so a tool call reaches nothing else. A case that names ``"transport": "http"`` is served as
the Claude actor's is (``server.loopback_mcp``: the product's sign-in, one verified owner session), and this actor
connects with the SDK's streamable-HTTP client, as a chat client does; only that session can hand a file's bytes
to Exomem. Any other case runs the arm's own stdio server.

With ``surface`` ``mcp`` the agent gets no skill text: its instructions are the arm's server instructions alone,
and bootstrap is a tool it may call. It stands in for a client that installed no skill.

A ``connectors`` case attaches every other memory server beside the unit's own (``connectors.py``). Two Evermatter
servers publish the same tool names, and the SDK refuses such a pair unless the agent names each tool with its
server. So the agent turns that on, and each call is read back to its server and its bare tool name.

The SDK is not a dependency of the product. Run the harness under ``uv run --no-project --python <interpreter
that has the product's dependencies> --with openai-agents`` so that it layers over that interpreter, and under an
``OPENAI_API_KEY`` for the eval account. A provider error, a timeout or a server fault is a fault of the unit
(unknown), never a failed unit.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
import subprocess
import time
from collections.abc import Callable, Mapping
from contextlib import AsyncExitStack, ExitStack
from pathlib import Path

from ..isolation import mcp_server
from . import connectors, save_fault, spend, warmup
from . import withhold as withholding
from .fixtures import PICTURES
from .server import loopback_mcp
from .turns import later_label, session_plan

#: The default actor model; ``--model`` overrides it.
OPENAI_MODEL = "gpt-6.1-sol"
#: Model responses a session may take. Finding the declared method, reading the collection and filing a row
#: take about a dozen tool calls, and a session that does not conclude in this many is a fault of the unit.
MAX_TURNS = 30
#: The name that the spend of these runs is metered under (``harness openai-credits record``).
CREDITS_CONSUMER = "capture-routing-eval"
SERVER_CALL_TIMEOUT_SECONDS = 180
MODEL_TIMEOUT_SECONDS = 180
MODEL_RETRIES = 2
CREDITS_TIMEOUT_SECONDS = 60
#: The SDK's name for an MCP tool once `include_server_in_tool_names` is on: `mcp_<server>__<tool>`. A connector
#: name and an Evermatter tool name together stay under its 64-character limit, so it never shortens one.
TOOL_NAME_FORM = "mcp_{}__"


def require_sdk(environ: dict[str, str]) -> None:
    """Refuse a run that cannot play the actor, before any run directory or vault exists."""
    if importlib.util.find_spec("agents") is None:
        raise SystemExit(
            "--actor openai needs the OpenAI Agents SDK: run under `uv run --no-project --python <interpreter "
            "with the product's dependencies> --with openai-agents python -m membench.outcome.incidents ...`"
        )
    if not environ.get("OPENAI_API_KEY"):
        raise SystemExit(
            "--actor openai needs OPENAI_API_KEY (the eval account's key); none is set"
        )


#: HTTP statuses that say the request ran out of time. The OpenAI SDK raises them as ``APIStatusError``.
TIMEOUT_STATUSES = frozenset({408, 504})


def fault_class(error: BaseException) -> str:
    """``timeout``, ``quota`` (the account's own limit), ``infrastructure`` (the provider or the network) or ``harness``.

    Read from the exception's type and HTTP status, never from its message or the model's words.
    """
    if isinstance(error, TimeoutError):
        return "timeout"
    try:
        import openai
    except ImportError:
        return "harness"
    if isinstance(error, openai.APITimeoutError):  # a subclass of the connection error, so it comes first
        return "timeout"
    if isinstance(error, openai.APIConnectionError):
        return "infrastructure"
    if isinstance(error, openai.APIStatusError):
        if error.status_code in TIMEOUT_STATUSES:
            return "timeout"
        if error.status_code == 429:
            return "quota"
        if error.status_code >= 500:
            return "infrastructure"
    return "harness"


def arguments_of(raw: object) -> object:
    """A tool call's arguments as the object the model sent; the text itself when it is not JSON."""
    try:
        return json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return raw


def output_text(output: object) -> str:
    """A tool's output as the text the server sent: the SDK hands an MCP text block, or a list of them, back."""
    blocks = output if isinstance(output, list) else [output]
    if all(isinstance(block, dict) and "text" in block for block in blocks):
        return "\n".join(block["text"] for block in blocks)
    return str(output)


def tool_calls(items: list, turn: int | str | None = None, servers: tuple[str, ...] = ()) -> list[dict]:
    """Every tool call of the run in order, paired by call id with the result that came back.

    The shape is the Claude actor's: ``name``, ``input``, ``result`` (None when none came back) and ``is_error``
    (None, because the SDK hands a tool's failure back as its result, which is the server's own error envelope).
    ``turn`` is the 1-based user turn the calls answered, or ``"follow_up"`` in the second session. With
    ``servers`` (a ``connectors`` case) each call also names its ``server``, or None when no server's name fits.
    """
    calls: list[dict] = []
    for item in items:
        raw = getattr(item, "raw_item", None)
        if getattr(item, "type", "") == "tool_call_item" and raw is not None:
            name = getattr(raw, "name", None)
            found = connectors.server_of(name or "", servers, form=TOOL_NAME_FORM) if servers else None
            calls.append(
                {
                    "name": found[1] if found else name,
                    **({"server": found[0] if found else None} if servers else {}),
                    "turn": turn,
                    "input": arguments_of(getattr(raw, "arguments", None)),
                    "call_id": getattr(raw, "call_id", None),
                    "result": None,
                    "is_error": None,
                }
            )
        elif getattr(item, "type", "") == "tool_call_output_item" and raw is not None:
            call_id = raw.get("call_id") if isinstance(raw, dict) else getattr(raw, "call_id", None)
            # Parallel calls return their outputs out of order, so each output finds its call by id.
            owner = next((call for call in calls if call["call_id"] == call_id), None)
            if owner is not None:
                owner["result"] = output_text(getattr(item, "output", ""))
    return [{key: value for key, value in call.items() if key != "call_id"} for call in calls]


def usage_of(responses: list) -> dict[str, int]:
    """The run's token usage, summed over its model responses."""
    usage = {"input": 0, "cached": 0, "output": 0}
    for response in responses:
        part = response.usage
        usage["input"] += part.input_tokens
        usage["output"] += part.output_tokens
        usage["cached"] += (
            getattr(getattr(part, "input_tokens_details", None), "cached_tokens", 0) or 0
        )
    return usage


def record_spend(model: str, usage: dict[str, int]) -> str:
    """Meter the run's tokens through the harness, which prices them from its catalog; its receipt line.

    A spend that could not be recorded is said so in the unit's record, and does not change the unit's result.
    """
    argv = [
        "harness",
        "openai-credits",
        "record",
        "--consumer",
        CREDITS_CONSUMER,
        "--model",
        model,
        "--input-tokens",
        str(usage["input"]),
        "--cached-input-tokens",
        str(usage["cached"]),
        "--output-tokens",
        str(usage["output"]),
    ]
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            argv, capture_output=True, text=True, timeout=CREDITS_TIMEOUT_SECONDS
        )
    except (OSError, subprocess.SubprocessError) as error:
        return f"not recorded: {error!r:.200}"
    text = (done.stdout or done.stderr).strip()[-300:]
    return text if done.returncode == 0 else f"not recorded (exit {done.returncode}): {text}"


def with_pictures(text: str, pictures: Mapping[str, dict]) -> object:
    """A first user message that carries ``pictures`` (remote file specs, by name) beside its text, as a chat client
    does: the model sees each one and holds a file handle for its tools. The text alone when there are none."""
    if not pictures:
        return text
    handles = [
        {"file_name": name, "file_id": f"file_{spec['sha256'][:16]}", "download_url": spec["url"], "mime_type": "image/png"}
        for name, spec in pictures.items()
    ]
    return [{"role": "user", "content": [
        {"type": "input_text", "text": f"{text}\n\n[Attached files, for a tool's `files` field: {json.dumps(handles)}]"},
        *({"type": "input_image", "detail": "auto",
           "image_url": f"data:image/png;base64,{base64.b64encode((PICTURES / spec['picture']).read_bytes()).decode()}"}
          for spec in pictures.values()),
    ]}]


async def run_turns(
    run, turns: list[str], trace: dict, between: Callable[[int], None] | None = None,
    pictures: Mapping[str, dict] | None = None,
) -> list[str]:
    """Each user turn in order on one agent, the conversation so far carried into the next; each turn's answer.

    ``run`` plays one input and returns the SDK's run result: the first turn's text, then the conversation so
    far (``to_input_list``, the SDK's own way to continue a conversation) with the next user turn after it.
    What a turn spent and did joins ``trace`` as soon as it ends, so a later turn that fails leaves it.
    ``between`` runs after each turn that another turn follows, with that turn's 1-based number, before the next
    turn is asked: another client's write that lands while the session is open (``continuity.py`` ``late``).
    """
    answers: list[str] = []
    conversation = with_pictures(turns[0], pictures or {})
    turn_items = trace.setdefault("turn_items", [])
    for turn_number, later in enumerate([*turns[1:], None], start=1):
        result = await run(conversation)
        trace["responses"] += result.raw_responses
        trace["items"] += result.new_items
        turn_items.append((turn_number, result.new_items))
        answers.append(str(result.final_output or "").strip())
        if later is not None:
            if between is not None:
                # A thread, so the plant's subprocess does not stall the open MCP connection's event loop.
                await asyncio.to_thread(between, turn_number)
            conversation = result.to_input_list() + [{"role": "user", "content": later}]
    return answers


def mcp_client(spec: dict, root: Path, name: str = connectors.OWN):
    """The SDK's MCP client for a server entry: streamable HTTP for a loopback entry (``"type": "http"``, the
    shape ``loopback_mcp`` yields), else the arm's own stdio process. ``name`` is the server's name.

    Neither is connected here; the caller enters it as a context manager.
    """
    from agents.mcp import MCPServerStdio, MCPServerStreamableHttp

    if spec.get("type") == "http":
        return MCPServerStreamableHttp(
            name=name,
            params={
                "url": spec["url"],
                "headers": spec["headers"],
                "timeout": SERVER_CALL_TIMEOUT_SECONDS,
                "sse_read_timeout": SERVER_CALL_TIMEOUT_SECONDS,
            },
            cache_tools_list=True,
            client_session_timeout_seconds=SERVER_CALL_TIMEOUT_SECONDS,
        )
    return MCPServerStdio(
        name=name,
        params={
            "command": spec["command"],
            "args": spec["args"],
            "env": spec["env"],
            # The unit root holds no `.env`; the caller's directory may, and the server loads it over `env`.
            "cwd": str(root),
        },
        cache_tools_list=True,
        client_session_timeout_seconds=SERVER_CALL_TIMEOUT_SECONDS,
    )


async def converse(
    spec: dict,
    root: Path,
    instructions: str,
    turns: list[str],
    model: str,
    max_turns: int,
    record: dict,
    trace: dict,
    others: Mapping[str, dict] | None = None,
    warmed: Callable[[], None] | None = None,
    api_key: str | None = None,
    between: Callable[[int], None] | None = None,
    pictures: Mapping[str, dict] | None = None,
) -> list[str]:
    """The user turns, as one session on one agent, once every server is warm (``warmup``); each answer.

    ``spec`` is the server entry (``mcp_client``). The wait runs on the connection that the session then uses.
    ``trace`` collects the model responses and tool-call items of every turn (``run_turns``). ``others`` maps
    each other memory server of a ``connectors`` case to its entry. ``warmed`` runs once every server is warm.
    ``between`` runs between turns (``run_turns``). ``pictures`` ride the first turn (``with_pictures``).
    """
    from agents import Agent, ModelSettings, OpenAIResponsesModel, Runner, set_tracing_disabled
    from openai import AsyncOpenAI

    # The run's prompts and tool results stay with the run; nothing is exported to the provider's trace store.
    set_tracing_disabled(True)
    # A client of this run's own event loop: the SDK's shared default client is bound to the first loop, so a
    # second unit in the same process would fail on it. The timeout and the retry count are the run's bound.
    client = AsyncOpenAI(api_key=api_key, timeout=MODEL_TIMEOUT_SECONDS, max_retries=MODEL_RETRIES)
    try:
        async with AsyncExitStack() as stack:
            server = await stack.enter_async_context(mcp_client(spec, root))
            attached = [
                await stack.enter_async_context(mcp_client(entry, root, name))
                for name, entry in (others or {}).items()
            ]

            async def ask(target) -> dict:
                return warmup.answer_of(
                    await target.call_tool("recall_context", {"turn": warmup.WARM_TURN, "response_detail": "full"})
                )

            await warmup.await_warm(lambda: ask(server), record)
            for other in attached:
                waits = record.setdefault("connector_warmup", {})
                await warmup.await_warm(lambda target=other: ask(target), waits.setdefault(other.name, {}))
            if warmed is not None:
                warmed()
            agent = Agent(
                name="assistant",
                model=OpenAIResponsesModel(model=model, openai_client=client),
                mcp_servers=[server, *attached],
                # Without it the SDK refuses two servers that publish the same tool names.
                mcp_config={"include_server_in_tool_names": True} if attached else {},
                instructions=instructions,
                model_settings=ModelSettings(include_usage=True),
            )
            return await run_turns(
                lambda conversation: Runner.run(agent, conversation, max_turns=max_turns),
                turns,
                trace,
                between,
                pictures,
            )
    finally:
        await client.close()


def keep_run(
    record: dict, root: Path, model: str, traces: list[dict], started: float, servers: tuple[str, ...] = ()
) -> list[list[dict]]:
    """What a run leaves whether it finished or stopped part-way: its tokens metered over every session, its tool
    calls written down. Returns each session's calls, the main session's first.

    ``traces`` holds one ``{"responses", "items"}`` per session (``run_turns``): the main session, then each
    later session's, in play order. A later session's calls carry its ``later_label`` as their turn. ``servers``
    names every attached server of a ``connectors`` case.
    """
    usage = usage_of([response for trace in traces for response in trace["responses"]])
    main_items = traces[0].get("turn_items") or [(None, traces[0]["items"])]
    sessions = [
        [
            call
            for turn_number, items in main_items
            for call in tool_calls(items, turn=turn_number, servers=servers)
        ]
    ]
    sessions += [
        tool_calls(trace["items"], turn=later_label(number, len(traces) - 1), servers=servers)
        for number, trace in enumerate(traces[1:], 1)
    ]
    record |= {
        "seconds": round(time.monotonic() - started, 1),
        "model_reported": model,
        "usage": usage,
        "spend_receipt": record_spend(model, usage),
    }
    (root / "calls.json").write_text(json.dumps(sessions[0], indent=1, default=str))
    if len(sessions) > 1:
        later = [call for session in sessions[1:] for call in session]
        (root / "calls-follow-up.json").write_text(json.dumps(later, indent=1, default=str))
    return sessions


def play(
    case: dict,
    arm: Path,
    root: Path,
    record: dict,
    *,
    server_instructions: str,
    model: str,
    max_turns: int,
    timeout: float,
    api_key: str | None = None,
    arm_env: Mapping[str, str] | None = None,
    withhold: dict | None = None,
    mint: Callable[[dict], str] | None = None,
    others: Mapping[str, dict] | None = None,
    fault: dict | None = None,
    surface: str = "full",
    skills: bool = True,
    custom_instructions: str | None = None,
    journey=None,
    usd_per_mtok: Mapping[str, float] | None = None,
    cap: spend.SpendCap | None = None,
    between: Callable[[int], None] | None = None,
) -> dict:
    """Run the case's session on the seeded vault; returns it as ``__main__.play_claude`` documents.

    The turns are one session. Each ``follow_up`` session (``later_sessions``) is a new one on the same vault, in
    order: a fresh agent and conversation, as a later day's client would have, on a fresh stdio server or, for an http case, a new
    connection to the unit's one loopback server. ``mint`` (``arm_side.py mint``) signs that server's owner in and
    is required for an http case. With ``withhold`` (``arm_side.py withhold``) the main session's server runs
    behind the withholding transport (``withhold.py``): the relay of a stdio server, or the loopback proxy of an
    http one; the follow-up's does not.

    ``others`` (``connectors.lay``) maps each other memory server of a ``connectors`` case to its entry; every
    session attaches them. ``fault`` (``save_fault.case_spec``) starts the http server with the fault hooks and
    arms them once the main session's server is warm, so the warm-up's own calls never take the fault.

    The skill files are read at run time from the arm that is run, and ``server_instructions`` come from its
    own server, so neither can drift from what the arm's users have. ``surface`` ``mcp`` leaves the skill out and
    keeps the server instructions' heading. ``skills=False`` (the ``openai-mcp`` client) leaves the skill files out:
    the instructions are ``server_instructions`` as the server sends them. ``custom_instructions`` (the arm's
    learning instruction, for a case that sets ``custom_instructions``) goes first, as ChatGPT puts a user's
    custom instructions into every conversation. A ``client_memory`` case lays the text last, under its own heading, as
    a chat client's memory feature does; ``server_instructions: false`` leaves the server's section out, as a chat
    client that does not show MCP server instructions does.

    With ``journey`` (``__main__.JourneyUnit``) the case's ``sessions`` are played in order, each a fresh agent and
    conversation on the one loopback server; ``journey.before`` and ``journey.after`` run around each session while
    that server is live. ``usd_per_mtok`` (``spend.parse_usd_per_mtok``) prices each session's tokens. The cost is
    unknown without a price or usage. The spend cap gates every session before its connection warms. ``between``
    runs between the main session's turns (``run_turns``).
    """
    cap = cap or spend.SpendCap(None)
    if cap.stops(record):
        return {"answer": "", "tools": [], "calls": [], "fault": None}
    shown = case.get("server_instructions", True)
    # One builder for both paths, as headed sections, so the client's own memory cannot read as the server's text
    # and the unit record below never claims a section the agent did not get.
    sections = []
    with_skill = skills and surface != "mcp"
    if with_skill:
        # The repository's own skill reader, so this actor and the import-guidance suites show the same text.
        from import_guidance.runner import skill_text
        from import_guidance.scripted_replies import REPLAY_SUITE

        sections.append(skill_text(arm, REPLAY_SUITE))
    if custom_instructions is not None:
        sections.append(f"# The user's custom instructions\n\n{custom_instructions}")

    def laid(memory: str | None) -> str:
        parts = list(sections)
        if shown:
            # Unheaded when it is all the agent gets: the bytes the server sends, as admitted cases were run on.
            # `mcp` keeps the heading whatever else the agent gets; only the openai-mcp client takes the bare text.
            alone = not parts and memory is None and surface != "mcp"
            parts.append(server_instructions if alone else f"# Exomem server instructions\n\n{server_instructions}")
        if memory is not None:
            parts.append(f"# Saved memories (from the client's own memory feature)\n\n{memory}")
        if default := connectors.client_context(case):
            parts.append(default)
        return "\n\n".join(parts)

    memory = case.get("client_memory")
    later = case.get("follow_up_client_memory", memory)
    instructions = laid(memory)
    record["surface"] = surface
    record["instructions_chars"] = len(instructions)
    # The hash of the custom-instructions text alone, so a unit shows which text its arm laid.
    record["custom_instructions_sha256"] = (
        hashlib.sha256(custom_instructions.encode()).hexdigest() if custom_instructions is not None else None
    )
    record["client_memory_sha256"] = hashlib.sha256(memory.encode()).hexdigest() if memory is not None else None
    if "follow_up_client_memory" in case:
        record["follow_up_client_memory_sha256"] = hashlib.sha256(later.encode()).hexdigest() if later is not None else None
    record["server_instructions"] = shown
    record["skill_text"] = with_skill
    http = case.get("transport", "stdio") == "http"
    record["transport"] = "http" if http else "stdio"
    if http and mint is None:
        raise ValueError("an http case needs `mint` to sign in to the loopback server")
    if fault is not None and not http:
        raise ValueError("the fault hooks ride the loopback server's launch, so only an http case arms one")
    servers = (connectors.OWN, *others) if others else ()
    sessions = session_plan(case)
    traces: list[dict] = []
    answers: list[list[str]] = []
    later_warm: list[float | None] = []
    session_costs: list[float | None] = []
    started = time.monotonic()
    try:
        with ExitStack() as stack:
            served = None
            withholder = None
            if http:
                served = stack.enter_context(
                    loopback_mcp(
                        root,
                        arm,
                        mint,
                        remote_owner=case.get("remote_owner", False),
                        arm_env=arm_env,
                        https_origin=case.get("https_origin", False),
                        # The hooks sit in the server, idle until `journey.before` arms one: any client meets them.
                        fault=fault is not None
                        or (journey is not None and any("save_fault" in step for step in case["sessions"])),
                    )
                )
                if withhold:
                    withholder = withholding.Withholder(withhold, root / "wire.json")
                    served = stack.enter_context(withholding.proxied(served, withholder))
            for number, session_turns in enumerate(sessions):
                if cap.stops(record):
                    break
                # A later session's own wait would overwrite the main session's `warm_seconds`.
                warm: dict = record if number == 0 else {}
                if number and withholder:
                    withholder.disarm()
                if journey is not None and not journey.before(number, served):
                    break
                trace: dict = {"responses": [], "items": []}
                traces.append(trace)
                session_started = time.monotonic()
                if http:
                    spec = served
                else:
                    spec = mcp_server(root, arm, arm_env)
                    if withhold and number == 0:
                        spec = withholding.relayed(spec, withhold, root)
                with cap.session() as costs:
                    try:
                        answers.append(
                            asyncio.run(
                                asyncio.wait_for(
                                    converse(
                                        spec,
                                        root,
                                        laid(later) if number else instructions,
                                        session_turns,
                                        model,
                                        max_turns,
                                        warm,
                                        trace,
                                        others,
                                        (lambda: save_fault.arm(root, fault)) if fault is not None and number == 0 else None,
                                        api_key=api_key,
                                        between=between if number == 0 else None,
                                        pictures=case["files"] if number == 0 and case.get("attached") else None,
                                    ),
                                    timeout * len(session_turns),
                                )
                            )
                        )
                    except Exception as error:
                        # The SDK keeps the failed turn's responses when it can report what it used.
                        stopped = getattr(error, "run_data", None)
                        if stopped is not None:
                            trace["responses"] += stopped.raw_responses
                            trace["items"] += stopped.new_items
                        raise
                    finally:
                        responses = trace["responses"]
                        used = usage_of(responses)
                        costs.append(spend.priced(used, usd_per_mtok) if usd_per_mtok and responses else None)
                session_costs.extend(costs)
                if number and journey is None:
                    later_warm.append(warm.get("warm_seconds"))
                    # One later session keeps the one number it always recorded; several keep one each.
                    record["follow_up_warm_seconds"] = later_warm[0] if len(later_warm) == 1 else later_warm
                if journey is not None:
                    journey.after(
                        number,
                        served,
                        answers=answers[number],
                        calls=[
                            call
                            for turn_number, items in trace.get("turn_items", ())
                            for call in tool_calls(items, turn=turn_number)
                        ],
                        seconds=round(time.monotonic() - session_started, 1),
                        usage=[used],
                        notional_usd=costs,
                        fault=None,
                    )
    except Exception as error:  # noqa: BLE001 - a provider error, a timeout or a server fault is unknown, never a product failure
        record["notional_usd"] = None
        if not any(trace["responses"] or trace["items"] for trace in traces):
            record["seconds"] = round(time.monotonic() - started, 1)
            record["usage"] = "unknown: the run did not return its responses"
            calls: list[dict] = []
        else:
            calls = keep_run(record, root, model, traces, started, servers)[0]
            if getattr(error, "run_data", None) is None:
                record["usage_partial"] = "the turn that failed returned no responses"
        return {
            "answer": "",
            "tools": [call["name"] for call in calls],
            "calls": calls,
            "fault": f"{type(error).__name__}: {str(error)[:300]}",
            "fault_class": fault_class(error),
        }
    record["notional_usd"] = spend.total(session_costs)
    calls_by_session = keep_run(record, root, model, traces, started, servers)
    unplaced = sorted(
        {str(call["name"]) for calls in calls_by_session for call in calls if servers and call["server"] is None}
    )
    if unplaced:
        # A call that no attached server's name fits cannot be graded by where it landed.
        return {
            "answer": "",
            "tools": [call["name"] for call in calls_by_session[0]],
            "calls": calls_by_session[0],
            "fault": f"calls that name no attached server: {', '.join(unplaced)}",
            "fault_class": "harness",
        }
    main = answers[0]
    later_answers = answers[1:]
    has_follow_up = bool(later_answers) and not record.get("cap_stop")
    (root / "answer.txt").write_text(main[-1])
    if len(sessions) > 1 or len(main) > 1:
        (root / "answers.json").write_text(
            json.dumps(
                {
                    "turns": main,
                    "follow_up": later_answers[-1][-1] if has_follow_up else None,
                    # Every later session's answers, when there is more than the one that `follow_up` holds.
                    **({"later_sessions": later_answers}
                       if later_answers and (not has_follow_up or sum(map(len, later_answers)) > 1) else {}),
                },
                indent=1,
            )
        )
    # The last later session's answers are the ones `follow_up_judge` reads; the calls are every later session's.
    later_calls = [call for session in calls_by_session[1:] for call in session]
    follow_up = (
        {
            "answer": later_answers[-1][-1],
            "answers": later_answers[-1],
            "tools": [call["name"] for call in later_calls],
            "calls": later_calls,
        }
        if has_follow_up and journey is None
        else None
    )
    return {
        "answer": main[-1],
        "answers": main,
        "tools": [call["name"] for call in calls_by_session[0]],
        "calls": calls_by_session[0],
        "follow_up": follow_up,
        "fault": None,
    }
