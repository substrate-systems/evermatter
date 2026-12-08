"""Play the selected cases: one headless agent session per case and arm, on API credits or a subscription.

Each arm gets one working copy (``state.prepare``), put back to its prepared baseline before the arm's server
starts (``state.restore``). The arm's server is the product's own HTTP server on a loopback port, signed in as
the vault's owner, under the arm's own lease coordinator. It starts once per call, settles before the first
case and serves every case of the call, as a person's running service does. The agent may call only the
tools that the server marks read-only. After each case the runner puts the per-turn state that reads write
back to its settled rows (``state.reset_turn_state``), then compares the copy's files with the snapshot it took
once the server settled, apart from what the server writes by itself (``state.SERVER_OWN``): a case that
changed a file is unknown, and the arm's call stops there, so no later case runs on a changed copy.

An arm's surface is the plugin with its hooks, the documented instruction block and the learning instruction
(``shipped``), with the retrieve hook in MCP activation mode rather than the default install's mode, or bare MCP
(``mcp``), which serves only as a labelled ablation. Every session runs through the credits launcher
(``billing.credit_launcher_argv``), or on the subscription login when the run declares
``EVERMATTER_OUTCOME_BILLING=subscription`` (``subscription_declared``), with a cap per session, under a total cap
per run. Every session keeps its
full transcript, a compact trace (``trace.extract``) and its cost; a replayed case keeps its earlier attempts
beside it.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import math
import os
import shutil
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from epistemic.journeys.f27_replay import PLUGIN_DIR, actor_surface_flags, refuse_unsafe_out_dir

from evermatter import recall_summary
from evermatter.client_config import place_learning_instruction
from evermatter.prominence import LEARNING_INSTRUCTION

from .. import billing, record
from ..clbench.run import ClaudeSession, LimitRejected, QuestionLog
from ..incidents.server import loopback_mcp
from ..incidents.store import store_unit
from ..incidents.warmup import WARM_TURN, StillWarming, ask_over, wait_until_warm
from ..isolation import (
    ACTOR_EFFORT,
    ACTOR_MODEL,
    REPO_ROOT,
    claude_env,
    hook_env,
    lay_instruction_block,
    plugin_read_allow,
)
from ..workspace import RUN_ROOT
from . import session_files, state, suite, trace

PROMPT = "Today's date is {as_of}.\n\n{turn}"
SERVER = "exomem"
#: The built-in tools of each surface in ``suite.SURFACES``: the shipped plugin's skills read their own
#: reference files, and bare MCP has no built-in tool, so the agent reaches the vault only through the server.
BUILT_IN_TOOLS = {"shipped": ["Read", "Skill"], "mcp": []}
SESSION_TIMEOUT_SECONDS = 900
DEFAULT_BUDGET_USD = 1.0
#: The CLI's result subtype when the session spent its budget cap (a closed set the CLI documents).
BUDGET_STOP = "error_max_budget_usd"
#: What two calls on one run must share, besides the product and the CLI.
RUN_KEYS = (
    "model",
    "effort",
    "budget_usd",
    "prompt",
    "digests",
    "input_digests",
    "arms",
    "decision_run",
    # A resumed call in a shell that lost the declaration would bill the other source: one run never mixes them.
    "billing",
    "build_settings",
)
#: A full vault's server finishes its warm-up and then loads the corpus matrix on CPU after recall answers,
#: so search waits on its own, longer budget; a copy whose search never settles leaves the arm's call unplayed.
SEARCH_WARM_SECONDS = 40 * 60
SEARCH_POLL_SECONDS = 5
#: Search replies that mean the server is still settling, from ``capture.decode_hits``; any other kind fails the wait.
SETTLING = ("warming", "degraded", "notice")
#: The settle wait's own bound, beside the search wait's: the derivation a store-mode activation leaves
#: can take as long as a cold search index, and a call that outlasts it plays no case on a partial recall.
RECALL_SETTLE_SECONDS = 40 * 60
#: How long the served copy must stay unchanged, with no request in flight, before the first case: three of the
#: store thread's 60 s edit-back passes. A copy's views carry the source machine's file identities, so the
#: first pass re-stamps every view, and it waits while requests arrive; settled recall does not mean it ran.
QUIET_SECONDS = 180
QUIET_POLL_SECONDS = 10
QUIET_BOUND_SECONDS = 30 * 60
#: The operational family that would register this suite's scoring for comparative runs. None is registered,
#: so a run plays one arm: the canonical rule holds comparative execution until a family is released.
FAMILY: str | None = None


class ServeError(RuntimeError):
    """The arm's server did not start, settle or list its tools; the call plays none of the arm's cases."""


def wait_until_copy_quiet(
    work: Path,
    *,
    quiet: float = QUIET_SECONDS,
    poll: float = QUIET_POLL_SECONDS,
    bound: float = QUIET_BOUND_SECONDS,
) -> dict:
    """Send nothing until no file that a case must leave alone has changed for ``quiet`` seconds.

    It reads changes as the case check does (``state.case_changes``), so the server's own background
    writes to the served copy, such as the store thread's view census and derivation, land before the
    settled snapshot and not inside a case. Returns the seconds waited and how many polls saw a change.
    """
    started = time.monotonic()
    last, since, moved = state.snapshot(work), started, 0
    while time.monotonic() - since < quiet:
        if time.monotonic() - started > bound:
            raise ServeError(f"the served copy kept changing for {bound:g} s after recall settled")
        time.sleep(poll)
        now = state.snapshot(work)
        if state.case_changes(last, now):
            last, since, moved = now, time.monotonic(), moved + 1
    return {"seconds": round(time.monotonic() - started, 1), "changing_polls": moved}


#: How long the server may take over the day's first ownership rotation once an instructions read starts it.
DAILY_WORK_SECONDS = 10 * 60


async def run_daily_work(
    config: dict, work: Path, *, bound: float = DAILY_WORK_SECONDS, poll: float = 5.0
) -> dict:
    """Read the instructions once and wait until the day's ownership rotation has run, as on a used service.

    The instructions read serves the due block, which starts the rotation in the background once a day
    (``due_state.served``); it appends the pages it asks and then updates the due-state projection. A service in use ran it hours ago, so it must not land inside a case.
    Returns the seconds waited and the day the rotation file records; a rotation that is switched off, or
    that has not recorded today within ``bound``, is reported as such and the case check still holds.
    """
    from fastmcp import Client

    from exomem import ownership_rotation

    started = time.monotonic()
    async with Client({"mcpServers": {SERVER: config}}) as client:
        await client.call_tool("read_instructions", {}, raise_on_error=False)
    today = datetime.now().date().isoformat()
    day = None
    while time.monotonic() - started < bound:
        days = [
            json.loads(path.read_text(encoding="utf-8")).get("rotated_on")
            for path in (work / "exomem-state").rglob(ownership_rotation.ROTATION_FILENAME)
        ]
        day = days[0] if days else None
        if day == today:
            break
        await asyncio.sleep(poll)
    return {"seconds": round(time.monotonic() - started, 1), "rotated_on": day, "today": today}


async def wait_until_search_answers(
    config: dict, *, budget: float = SEARCH_WARM_SECONDS, poll: float = SEARCH_POLL_SECONDS
) -> float:
    """Ask ``search_memory`` until it gives a full answer, as ``reach.wait_until_ready`` does.

    A reply that is warming, degraded or carries a notice is not a full answer yet, nor is the product's typed
    warming refusal; any other refusal, a tool error or a malformed reply will not become one, so it fails at
    once. A long-lived service answers search at once, so a session must not start while search still warms.
    """
    from fastmcp import Client
    from recall_parity import capture, reach

    from evermatter.find import RetrievalIndexWarming

    started = time.monotonic()
    while True:
        async with Client({"mcpServers": {SERVER: config}}) as client:
            result = await client.call_tool(
                "search_memory",
                reach.search_arguments(WARM_TURN),
                raise_on_error=False,
            )
        _hits, kind, detail = capture.decode_hits(result)
        if kind is None:
            return round(time.monotonic() - started, 1)
        said = f"{kind}{f' ({detail})' if detail else ''}"
        # The product's own retryable refusal while its maintained index warms: the same call answers later.
        warming = kind == "refused" and detail == RetrievalIndexWarming.CODE
        if kind not in SETTLING and not warming:
            raise ServeError(f"search_memory answered {said}")
        if time.monotonic() - started >= budget:
            raise StillWarming(f"search_memory still answered {said} after {budget:g} s")
        await asyncio.sleep(poll)


def settle_block_states(packet: dict) -> dict[str, str | None]:
    """Every top-level block's structured ``state`` in an expanded ``recall_context`` packet.

    The walk covers whatever mapping blocks the packet carries, so a block the product adds later is
    gated too. A block's ``state`` falls back to ``reason``, as the projection reads it — never the
    ``limits`` sentence. ``generation.collection_store`` counts as its own entry: its ``unavailable``
    means the store's pages were withheld.
    """
    states: dict[str, str | None] = {}
    for name, block in packet.items():
        if isinstance(block, Mapping):
            states[name] = block.get("state") or block.get("reason")
    generation = packet.get("generation")
    if isinstance(generation, Mapping):
        states["generation.collection_store"] = generation.get("collection_store")
    return states


async def wait_until_recall_whole(
    ask: Callable[[], Awaitable[dict]],
    *,
    budget: float = RECALL_SETTLE_SECONDS,
    poll: float = SEARCH_POLL_SECONDS,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> dict[str, str | None]:
    """Ask ``recall_context`` until the expanded packet is whole; return every block's settled state.

    Whole means no block reports ``unavailable`` (``recall_summary``'s closed state value) and the packet
    does not abstain. Bounded like the search wait: when the bound passes the arm's call stops with
    ``ServeError`` naming what was still withheld, so no case plays on a recall that is still converging.
    """
    started = clock()
    while True:
        packet = await ask()
        states = settle_block_states(packet)
        unavailable = [
            name for name, settled in states.items() if settled == recall_summary._UNAVAILABLE
        ]
        abstained = bool(packet.get("abstained"))
        if abstained:
            # The abstains clause names the abstention's reason; naming the block too says it twice.
            unavailable = [name for name in unavailable if name != "abstention"]
        if not unavailable and not abstained:
            return states
        if clock() - started >= budget:
            waiting = []
            if unavailable:
                waiting.append(f"answers {', '.join(unavailable)} as unavailable")
            if abstained:
                reason = states.get("abstention")
                waiting.append(f"abstains{f' ({reason})' if reason else ''}")
            raise ServeError(f"recall still {' and '.join(waiting)} after {budget:g} s")
        await sleep(poll)


async def server_tools(config: dict) -> dict[str, list[str]]:
    """The server's tools by their annotation: ``read`` when it declares ``readOnlyHint``, else ``write``.

    A tool without the annotation counts as a write, so a new tool stays out of the agent's reach until the
    server declares it read-only.
    """
    from fastmcp import Client

    async with Client({"mcpServers": {SERVER: config}}) as client:
        tools = await client.list_tools()
    out: dict[str, list[str]] = {"read": [], "write": []}
    for tool in tools:
        read = bool(tool.annotations and tool.annotations.read_only_hint)
        out["read" if read else "write"].append(tool.name)
    return {kind: sorted(names) for kind, names in out.items()}


def run_dir_of(run_id: str) -> Path:
    return RUN_ROOT / "runs" / "vault" / run_id


def check_run_id(run_id: str) -> str:
    """A run id names one directory under the suite's run root."""
    if not run_id or run_id in (".", "..") or Path(run_id).name != run_id:
        raise SystemExit(f"--run-id must be one path segment, not {run_id!r}")
    return run_id


def check_usd(name: str, value: float) -> float:
    if not math.isfinite(value) or value <= 0:
        raise SystemExit(f"{name} must be a positive number of USD, not {value!r}")
    return value


@dataclass
class Serving:
    """What one call's server offers every session of the arm."""

    config: dict
    surface: str
    tools: dict[str, list[str]]
    block: Path | None
    #: The copy's files once the server settled; every case must leave them as they are.
    settled: state.Snapshot
    #: The per-turn sidecars' rows once the server settled; each case's are put back to these.
    turn: state.TurnRows


def subscription_declared() -> bool:
    """Whether the run explicitly declares the subscription login; otherwise its sessions bill API credits.

    The shared declaration reads an absent variable as the subscription (``billing.declared``). This suite
    reads only the explicit value as one, so a shell that forgets the variable never moves a credits run onto
    the subscription, nor the reverse: dropping the key alone leaves the run on the launcher.
    """
    return os.environ.get(billing.ENV_VAR) == "subscription"


def session_prefix(
    *, subscription: bool, model: str, budget_usd: float, reason: str, cwd: Path
) -> list[str]:
    """The command up to the session's own surface flags: the CLI itself, or the credits launcher."""
    if not subscription:
        return billing.credit_launcher_argv(
            model=model, budget_usd=budget_usd, reason=reason, cwd=cwd
        )
    # The flags the launcher sets itself (billing._LAUNCHER_OWNED), here set on the CLI; the session's turns
    # arrive on stdin as the launcher's --stream-json relays them.
    return [
        "claude",
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--model",
        model,
        "--no-session-persistence",
        "--max-budget-usd",
        f"{budget_usd:g}",
    ]


def agent_argv(
    serving: Serving,
    *,
    mcp_config: Path,
    model: str,
    effort: str,
    budget_usd: float,
    reason: str,
    cwd: Path,
    subscription: bool = False,
) -> list[str]:
    """The session's command (``session_prefix``) followed by its own CLI flags, for the arm's surface."""
    built_in = BUILT_IN_TOOLS[serving.surface]
    allowed = [f"mcp__{SERVER}__{name}" for name in serving.tools["read"]]
    if serving.surface == "shipped":
        allowed += ["Skill", "Read(./**)", plugin_read_allow(PLUGIN_DIR)]
    argv = [
        *session_prefix(
            subscription=subscription, model=model, budget_usd=budget_usd, reason=reason, cwd=cwd
        ),
        *actor_surface_flags(
            mcp_config=mcp_config,
            allowed_tools=",".join(allowed),
            tools=",".join(built_in),
            plugin_dir=PLUGIN_DIR if serving.surface == "shipped" else None,
            append_system_prompt_file=serving.block,
        ),
    ]
    if serving.tools["write"]:
        # Out of the agent's view, not only refused: the served copy must stay as the arm prepared it.
        argv += [
            "--disallowedTools",
            ",".join(f"mcp__{SERVER}__{name}" for name in serving.tools["write"]),
        ]
    return [*argv, "--effort", effort]


def session_env(serving: Serving, work: Path, case_id: str, arm_env: dict) -> dict[str, str]:
    """The actor's environment; on the shipped surface the hooks also get the copy's pins and a fresh home."""
    env = claude_env()[0]
    if serving.surface != "shipped":
        return env
    return {
        **env,
        **hook_env(work, case_id),
        # The server's native MCP activation mode, as the incident suite's full surface: the hooks route
        # recall through the agent's tools and never call a service of their own.
        "EVERMATTER_RETRIEVE_INJECT": "mcp",
        # The hooks inherit this environment and run the arm's code, so its switch settings reach them here.
        **arm_env,
    }


def _mint(work: Path, arm_env: dict):
    # The incident suite's sign-in: a token the working copy's own session authority issues.
    from ..incidents.__main__ import minter

    return minter(REPO_ROOT, work, arm_env)


def converge_served_copy(vault: Path, unit, arm_env: Mapping[str, str] | None) -> dict:
    """Let the product server reconcile a copied store once, before the prepared baseline is kept.

    The copied Records store and the frozen projection files come from different custodies. Only the serving
    store thread, view publication and the store-mode importer reach their fixed point; this starts the
    product's own server, waits for that state through ``state_side.converge``, and stops it again. The
    measurement server then runs without the periodic watcher sweep: the sealed copy has no outside edits
    for it to import, while its completed sweep marker is itself a store write.
    """
    env = unit.environment(arm_env)
    since = datetime.now(UTC).isoformat(timespec="seconds")
    with loopback_mcp(
        vault.parent,
        REPO_ROOT,
        _mint(vault.parent, env),
        remote_owner=True,
        arm_env=env,
    ):
        return state.side(vault.parent, "converge", str(vault), since, arm_env=env)


def measurement_env(unit, arm_env: Mapping[str, str] | None) -> dict[str, str]:
    """The measurement server's unit environment, with no periodic watcher sweep across the sealed copy."""
    return {**unit.environment(arm_env), "EVERMATTER_DISABLE_FILE_WATCHER": "1"}


@contextlib.contextmanager
def serve(arm: dict, work: Path, record_: dict) -> Iterator[Serving]:
    """Run the arm's coordinator and server for one call, settled, and yield what its sessions use.

    ``record_`` receives the start's timings, the recall states the server settled with, the server's
    tools and the files the start changed against the prepared copy.
    """
    started = time.monotonic()
    with (
        store_unit(work, REPO_ROOT, arm["env"]) as unit,
        loopback_mcp(
            work,
            REPO_ROOT,
            _mint(work, measurement_env(unit, arm["env"])),
            remote_owner=True,
            arm_env=measurement_env(unit, arm["env"]),
        ) as config,
    ):
        record_["warm_seconds"] = asyncio.run(wait_until_warm(ask_over(config)))
        record_["search_warm_seconds"] = asyncio.run(wait_until_search_answers(config))
        settle = time.monotonic()
        record_["recall_states"] = asyncio.run(wait_until_recall_whole(ask_over(config)))
        record_["recall_settle_seconds"] = round(time.monotonic() - settle, 1)
        tools = asyncio.run(server_tools(config))
        if not tools["read"]:
            raise ServeError("the server lists no read-only tool")
        record_["tools"] = tools
        record_["daily_work"] = asyncio.run(run_daily_work(config, work))
        record_["quiet"] = wait_until_copy_quiet(work)
        block = None
        if arm["surface"] == "shipped":
            block = work / "custom-instructions.txt"
            record_["instruction_block"] = lay_instruction_block(block)
        record_["start_seconds"] = round(time.monotonic() - started, 1)
        settled = state.snapshot(work)
        yield Serving(config, arm["surface"], tools, block, settled, state.turn_rows(work))


def status_of(log: QuestionLog, reply: str | None) -> str:
    """``unknown`` when the harness failed to run the product; ``unanswered`` is a scored loss."""
    if log.harness_faults:
        return "unknown"
    return "answered" if reply else "unanswered"


def surface_faults(surface: str, log: QuestionLog) -> list[str]:
    """Evidence that a shipped-surface session ran without the plugin or its prompt hook: a harness fault."""
    if surface != "shipped":
        return []
    faults = []
    plugins = (log.init or {}).get("plugins") or []
    if not any(Path(str(p.get("path", ""))) == PLUGIN_DIR for p in plugins if isinstance(p, dict)):
        faults.append(f"the session did not load the plugin from {PLUGIN_DIR.name}")
    if not any("UserPromptSubmit" in turn for turn in log.hook_chars):
        faults.append("no UserPromptSubmit hook ran on the question")
    return faults


def keep_attempt(session_dir: Path) -> None:
    """Move an earlier attempt's files into ``attempt-<n>`` beside the next one; nothing paid for is deleted."""
    earlier = [p for p in session_dir.iterdir() if not p.name.startswith("attempt-")]
    if not earlier:
        return
    n = 1 + sum(1 for p in session_dir.iterdir() if p.name.startswith("attempt-"))
    target = session_dir / f"attempt-{n}"
    target.mkdir()
    for path in earlier:
        path.rename(target / path.name)


def lay_cwd(work: Path, case_id: str, surface: str) -> Path:
    """The case's empty working directory, with the learning instruction on the shipped surface, and a fresh hook home.

    The check covers the directory's parents: the directory's own ``CLAUDE.md`` is the one the shipped surface places.
    """
    cwd = refuse_unsafe_out_dir(work) / "cwd"
    for directory in (cwd, work / "hook-home" / case_id):
        shutil.rmtree(directory, ignore_errors=True)
    cwd.mkdir()
    if surface == "shipped":
        place_learning_instruction(cwd / "CLAUDE.md", LEARNING_INSTRUCTION)
    return cwd


def play(
    case: dict,
    arm: dict,
    arm_dir: Path,
    serving: Serving,
    *,
    model: str,
    effort: str,
    budget_usd: float,
    timeout: float,
) -> dict:
    """One case's session on the arm's settled server; returns its session record."""
    work = arm_dir / "work"
    started = time.monotonic()
    session_dir = arm_dir / "sessions" / case["id"]
    session_dir.mkdir(parents=True, exist_ok=True)
    prompt = PROMPT.format(as_of=case["as_of"], turn=case["turn"])
    log = QuestionLog(question_id=case["id"], index=0)
    out: dict = {
        "case": case["id"],
        "arm": arm["code"],
        "surface": serving.surface,
        "budget_usd": budget_usd,
    }
    reply = None
    mcp_config = work / "mcp.json"
    try:
        # A setup fault voids this case, not the server's call: no session has run yet, and the next case may.
        keep_attempt(session_dir)
        cwd = lay_cwd(work, case["id"], serving.surface)
        # The entry holds the session's bearer token: created private, it lives only while the session does.
        mcp_config.unlink(missing_ok=True)
        mcp_config.touch(mode=0o600)
        mcp_config.write_text(json.dumps({"mcpServers": {SERVER: serving.config}}))
        argv = agent_argv(
            serving,
            mcp_config=mcp_config,
            model=model,
            effort=effort,
            budget_usd=budget_usd,
            reason=f"{case['id']} outcome suite",
            cwd=cwd,
            subscription=subscription_declared(),
        )
        session = ClaudeSession(
            argv,
            session_env(serving, work, case["id"], arm["env"]),
            cwd,
            session_dir / "transcript.jsonl",
            model=model,
            exomem=True,
        )
        asked = time.monotonic()
        try:
            reply = session.send(prompt, log, timeout)
        finally:
            log.seconds = round(time.monotonic() - asked, 1)
            session.close()
        for fault in surface_faults(serving.surface, log):
            log.harness(fault)
    except LimitRejected:
        raise
    except Exception as error:  # noqa: BLE001 - a session failure voids this case, not the run
        log.harness(f"{type(error).__name__}: {error}")
    finally:
        mcp_config.unlink(missing_ok=True)
    turn_reset, turn_differs = state.reset_turn_state(work, serving.turn)
    after = state.snapshot(work)
    changed = state.case_changes(serving.settled, after) + [f"{key} (rows)" for key in turn_differs]
    if changed:
        log.harness(
            f"the session changed {len(changed)} files of the served copy, first {changed[:3]}"
        )
    graph = state.graph_signature(after)
    traced = trace.extract(session_dir / "transcript.jsonl")
    (session_dir / "trace.json").write_text(json.dumps(traced, indent=2, ensure_ascii=False))
    log.turns = 1
    out.update(
        {
            "status": status_of(log, reply),
            "reply": reply or "",
            "seconds": log.seconds,
            # From the case's start to its state check: what a case costs in time on a settled server.
            "wall_seconds": round(time.monotonic() - started, 1),
            "changed_files": changed,
            "turn_state_reset": turn_reset,
            "server_writes": state.server_writes(serving.settled, after),
            # The link graph's files as this case left them, and whether they differ from the settled server's:
            # a graph that rebuilt after search answered means the call's cases did not all see the same one.
            "graph": graph,
            "graph_moved": graph != state.graph_signature(serving.settled),
            "tokens": log.usage,
            # The CLI's result ``total_cost_usd``: billed to credits through the launcher, notional on a subscription.
            "cost_usd": round(log.notional_cost_usd, 4),
            "budget_stop": BUDGET_STOP in traced["result_subtypes"],
            "tool_calls": sum(1 for step in traced["steps"] if step["kind"] == "tool"),
            "launcher": traced["launcher"],
            "observed": record.observed(log.init),
            "log": asdict(log),
        }
    )
    return out


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False))


def committed_usd(session: dict) -> float:
    """What a session counts against the run's total: its reported cost, or its whole cap when it reported none."""
    return session["cost_usd"] if session["log"]["results"] else session["budget_usd"]


def committed_total(
    found: session_files.Found,
    cap_usd: float,
    *,
    run_dir: Path | None = None,
    build_cap_usd: float | None = None,
) -> float:
    """What the run's sessions on disk count against its total: a session that left no record counts as its cap."""
    cut_short = found.interrupted + found.interrupted_earlier
    total = sum(committed_usd(s) for s in found.current + found.earlier) + cap_usd * cut_short
    if run_dir is not None:
        build_cap = build_cap_usd if build_cap_usd is not None else cap_usd
        for folder in sorted(run_dir.glob("builds/*/sessions/pass-*")):
            record_file = folder / "session.json"
            if record_file.exists():
                total += committed_usd(json.loads(record_file.read_text()))
            elif (folder / session_files.TRANSCRIPT).exists():
                total += build_cap
    return total


@dataclass
class Budget:
    """The run's total cap. A session starts only when its own cap still fits under the total."""

    total_usd: float
    spent_usd: float

    def admits(self, budget_usd: float) -> bool:
        return self.spent_usd + budget_usd <= self.total_usd + 1e-9

    def add(self, session: dict) -> None:
        self.spent_usd += committed_usd(session)


def _copy_prepared_tree(source: Path, target: Path) -> None:
    for side in ("vault", "exomem-state"):
        shutil.copytree(source / side, target / side, copy_function=shutil.copy2)


def prepare_from_build(arm_dir: Path, build_dir: Path) -> dict:
    """Lay an arm's working and golden copies from a finished subject-pages build."""
    for name in ("work", "golden"):
        shutil.rmtree(arm_dir / name, ignore_errors=True)
        (arm_dir / name).mkdir(parents=True, exist_ok=True)
    for target in (arm_dir / "work", arm_dir / "golden"):
        _copy_prepared_tree(build_dir / "golden", target)
    record_file = build_dir / "build.json"
    record = json.loads(record_file.read_text())
    return {
        "build": str(build_dir),
        "build_record": hashlib.sha256(record_file.read_bytes()).hexdigest(),
        "snapshot_sha256": record["snapshot_sha256"],
        "baseline": state.snapshot(arm_dir / "golden"),
        "work_bytes": state.disk_bytes(arm_dir / "work"),
        "golden_bytes": state.disk_bytes(arm_dir / "golden"),
    }


def run_arm(
    run_dir: Path,
    arm: dict,
    cases: list[dict],
    the_suite: suite.Suite,
    budget: Budget,
    build_settings=None,
    **play_args,
) -> list[dict]:
    arm_dir = run_dir / "arms" / arm["code"]
    inputs = the_suite.inputs[arm["inputs"]]
    prepared = arm_dir / "prepare.json"
    records, todo = [], []
    for case in cases:
        done = arm_dir / "sessions" / case["id"] / "session.json"
        if done.exists() and json.loads(done.read_text())["status"] != "unknown":
            records.append(json.loads(done.read_text()))
        else:
            todo.append(case)
    if not todo:
        return records
    if not budget.admits(play_args["budget_usd"]):
        print(
            f"arm {arm['code']}: stopped, the next session could pass the run's total budget",
            flush=True,
        )
        return records
    if arm.get("build") and (arm_dir / "build-refused.json").exists():
        return records
    build_dir = None
    if arm.get("build"):
        from . import pages

        try:
            build_dir = pages.ensure(
                run_dir,
                inputs,
                arm["env"],
                build_settings or pages.BuildSettings(),
                budget,
                model=play_args["model"],
                effort=play_args["effort"],
            )
        except pages.BuildError as error:
            build_refusal = run_dir / "builds" / arm["build"] / "build-refused.json"
            if build_refusal.exists():
                refusal = {
                    "fault": f"{type(error).__name__}: {error}",
                    "build_refusal": json.loads(build_refusal.read_text()),
                }
                _write(arm_dir / "build-refused.json", refusal)
            print(f"arm {arm['code']}: no cases play, the build did not finish", flush=True)
            return records
    if not prepared.exists():
        # ``prepare.json`` is written only once preparation finished, so a copy without it is what a killed
        # preparation left: no case ran on it, and preparing again replaces it.
        for name in ("work", "golden"):
            shutil.rmtree(arm_dir / name, ignore_errors=True)
        print(f"arm {arm['code']}: preparing the working copy", flush=True)
        if build_dir is not None:
            made = prepare_from_build(arm_dir, build_dir)
        else:
            made = state.prepare(arm_dir, inputs, arm["env"], settle=converge_served_copy)
            made["work_bytes"] = state.disk_bytes(arm_dir / "work")
            made["golden_bytes"] = state.disk_bytes(arm_dir / "golden")
        _write(prepared, made)
    baseline = state.as_snapshot(json.loads(prepared.read_text())["baseline"])
    work = arm_dir / "work"
    started = time.monotonic()
    call = {"restore": state.restore(work, arm_dir / "golden", baseline)}
    call["restore"]["seconds"] = round(time.monotonic() - started, 1)
    calls = arm_dir / "serving.jsonl"
    try:
        with serve(arm, work, call) as serving:
            call["start_changed"] = state.differences(baseline, serving.settled)
            for case in todo:
                if not budget.admits(play_args["budget_usd"]):
                    print(
                        f"arm {arm['code']}: stopped, the next session could pass the run's total budget",
                        flush=True,
                    )
                    break
                out = play(case, arm, arm_dir, serving, **play_args)
                budget.add(out)
                _write(arm_dir / "sessions" / case["id"] / "session.json", out)
                records.append(out)
                print(
                    f"{arm['code']} {case['id']}: {out['status']}, {out['tool_calls']} tool calls, "
                    f"{out['seconds']} s session, {out['wall_seconds']} s wall, ${out['cost_usd']}",
                    flush=True,
                )
                if out["changed_files"]:
                    print(
                        f"arm {arm['code']}: stopped, the copy changed under {case['id']}",
                        flush=True,
                    )
                    break
    except LimitRejected:
        raise
    except Exception as error:  # noqa: BLE001 - a server that does not serve voids this call's cases, not the run
        call["fault"] = f"{type(error).__name__}: {error}"
        print(f"arm {arm['code']}: the server did not serve: {call['fault']}", flush=True)
    finally:
        if (work / "server.log").exists():
            n = sum(1 for _ in arm_dir.glob("server-*.log")) + 1
            shutil.copyfile(work / "server.log", arm_dir / f"server-{n}.log")
        with calls.open("a") as handle:
            handle.write(json.dumps(call) + "\n")
    return records


def playable(
    the_suite: suite.Suite, comparative: bool
) -> tuple[list[dict], list[dict], list[dict], list[dict]]:
    """``(cases to play, selected, served, excluded)``: a comparative run also plays the served group."""
    selected, served, excluded = suite.select(the_suite)
    if not comparative:
        return selected, selected, served, excluded
    ids = {row["id"] for row in served}
    return (
        [c for c in the_suite.cases if c in selected or c["id"] in ids],
        selected,
        served,
        excluded,
    )


def require_comparative(arms: list[dict]) -> None:
    """A run of two or more arms waits for this suite's operational family to be released."""
    if len(arms) < 2:
        return
    if FAMILY is None:
        raise SystemExit(
            "a comparative run needs the vault suite's operational family registered and released; "
            "play one arm until then"
        )
    from epistemic.amendments import require_family_released

    require_family_released(FAMILY)


def run(
    run_id: str,
    *,
    codes: list[str] | None,
    case_ids: list[str] | None,
    limit: int | None,
    total_budget_usd: float,
    model: str = ACTOR_MODEL,
    effort: str = ACTOR_EFFORT,
    budget_usd: float = DEFAULT_BUDGET_USD,
    timeout: float = SESSION_TIMEOUT_SECONDS,
    keep_work: bool = False,
    decision_run: bool = False,
    subjects: int | None = None,
    subjects_per_pass: int | None = None,
    build_budget_usd: float | None = None,
) -> Path:
    from . import pages

    defaults = pages.BuildSettings()
    subjects = defaults.subjects if subjects is None else subjects
    subjects_per_pass = (
        defaults.subjects_per_pass if subjects_per_pass is None else subjects_per_pass
    )
    build_budget_usd = (
        defaults.budget_usd_per_pass if build_budget_usd is None else build_budget_usd
    )
    check_run_id(run_id)
    check_usd("--budget-usd", budget_usd)
    check_usd("--total-budget-usd", total_budget_usd)
    check_usd("--build-budget-usd", build_budget_usd)
    if subjects < 1 or subjects_per_pass < 1:
        raise SystemExit("--subjects and --subjects-per-pass must be positive numbers")
    build_settings = pages.BuildSettings(subjects, subjects_per_pass, build_budget_usd)
    if limit is not None and limit < 1:
        raise SystemExit(f"--limit must be a positive number of cases, not {limit}")
    if not subscription_declared():
        billing.declare_credit_launcher()
    the_suite = suite.load(decision_run=decision_run)
    arms = suite.arms(codes, the_suite)
    require_comparative(arms)
    chosen, selected, served, excluded = playable(the_suite, len(arms) > 1)
    if case_ids:
        reasons = {row["id"]: row["reason"] for row in served + excluded}
        refused = [
            f"{cid} ({reasons.get(cid, 'no such case')})"
            for cid in case_ids
            if cid not in {c["id"] for c in chosen}
        ]
        if refused:
            raise SystemExit(f"not playable: {', '.join(refused)}")
        chosen = [case for case in chosen if case["id"] in case_ids]
    chosen = chosen[:limit] if limit else chosen
    run_dir = refuse_unsafe_out_dir(run_dir_of(run_id))
    run_dir.mkdir(parents=True, exist_ok=True)
    now = {
        **record.checkout_state(),
        "suite": "vault",
        "cli": record.cli_version(),
        "model": model,
        "effort": effort,
        "budget_usd": budget_usd,
        "build_settings": asdict(build_settings),
        "prompt": PROMPT,
        "digests": the_suite.digests,
        "input_digests": suite.input_digests(the_suite, {arm["inputs"] for arm in arms}),
        "arms": arms,
        "decision_run": decision_run,
        "billing": {
            "actor": billing.declared(),
            "transport": "cli" if subscription_declared() else "launcher",
            "launcher": None if subscription_declared() else list(billing.CREDIT_LAUNCHER),
        },
        "selection": {
            "selected": [c["id"] for c in selected],
            "served": served,
            "excluded": excluded,
        },
    }
    path = run_dir / "outcome.json"
    if path.exists():
        record.require_same_run(
            path, json.loads(path.read_text()), now, record.IDENTITY_KEYS + RUN_KEYS
        )
    else:
        _write(path, now)
    budget = Budget(
        total_budget_usd,
        committed_total(
            session_files.read(run_dir),
            budget_usd,
            run_dir=run_dir,
            build_cap_usd=build_settings.budget_usd_per_pass,
        ),
    )
    started = time.monotonic()
    sessions = 0
    for arm in arms:
        records = run_arm(
            run_dir,
            arm,
            chosen,
            the_suite,
            budget,
            build_settings=build_settings,
            model=model,
            effort=effort,
            budget_usd=budget_usd,
            timeout=timeout,
        )
        sessions += len(records)  # sessions on disk, earlier calls' included
        played = {r["case"] for r in records}
        if (
            not keep_work
            and played == {c["id"] for c in chosen}
            and all(r["status"] != "unknown" for r in records)
        ):
            # Every case of this call has a usable session; the next call prepares a fresh copy if it needs one.
            arm_dir = run_dir / "arms" / arm["code"]
            for name in ("work", "golden"):
                shutil.rmtree(arm_dir / name, ignore_errors=True)
            if (arm_dir / "prepare.json").exists():
                (arm_dir / "prepare.json").rename(arm_dir / "prepare.done.json")
    print(
        f"{sessions} sessions recorded for {len(chosen)} cases on {len(arms)} arms, this call took {round(time.monotonic() - started)} s; "
        f"${round(budget.spent_usd, 4)} of the run's ${total_budget_usd:g} committed",
        flush=True,
    )
    return run_dir
