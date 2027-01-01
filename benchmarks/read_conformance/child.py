"""One fixture's run, in its own process: build the vault, serve every case in Python and in the engine.

The process isolates its state before it imports the product, serves each case through the public door
as the oracle, asks the engine the same case at the same store revision, and writes one raw result per
case. Scoring happens in the parent, which never loads the product's state. Exiting ends every thread
and service this process started.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Iterator, Sequence
from contextlib import AsyncExitStack, contextmanager, nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from . import environment
from .cases import Case, load

PYTHON_CALL_SECONDS = 120.0
# The engine's own answer when no store exists to pin: the window cannot open, so nothing is asked.
NO_STORE = {"status": "fallback", "reason": "no_store", "reply": None, "records": [], "intents": [],
            "revision": None, "timings": {}}
# What a served read leaves for the worker to record. Two more kinds belong to the door's process alone: the row of the
# call (`call`) and the count of a caller's recalls (`recalled`).
_RECORDED = ("query_log", "heat", "served_context", "restated")


def _carried_out(vault: Path, asked: list[Any], recorder: Any) -> dict[str, list[Any]]:
    """The rows that an engine's intents become, in the shape the recorder reports Python's in.

    The worker records what a door's engine left to record, so its own function writes the rows here too. An intent
    that it would not know is reported as it is.
    """
    from mcp.client.session import DEFAULT_CLIENT_INFO

    from evermatter import read_door_control

    unknown = []
    for intent in asked:
        kind = intent.get("kind") if isinstance(intent, dict) else None
        if kind in _RECORDED:
            # The door adds who called, which here is the oracle's own client. Only a heat row names it.
            who = {"client": DEFAULT_CLIENT_INFO.name} if kind == "heat" else {}
            read_door_control._record(vault, {**intent, **who})  # noqa: SLF001
        else:
            unknown.append(intent)
    rows = recorder.delta()
    return {**rows, "unclassified": unknown} if unknown else rows


@contextmanager
def _packets() -> Iterator[list[Any]]:
    """The packet of each recall as Python released it, before its connector cut it to the caller's size."""
    from evermatter import recall_fit

    packets: list[Any] = []

    def fit(released: Any, *given: Any, **more: Any) -> Any:
        packets.append(json.loads(json.dumps(released, default=str)))
        return whole(released, *given, **more)

    whole = recall_fit.fit
    with mock.patch.object(recall_fit, "fit", fit):
        yield packets


def _from_its_own_start(rows: dict[str, list[Any]], before: dict[str, list[Any]]) -> dict[str, list[Any]]:
    """What a call wrote, with each place in the event chain counted as if the call ``before`` it had written no event.

    The two calls of a case write their receipts to one chain, so the second one's stand further down it.
    """
    moved = sum(len(events) for sink, events in before.items() if sink.startswith("governance:events"))

    def placed(value: Any) -> Any:
        if not isinstance(value, dict):
            return value
        return {name: held - moved if name in ("seq", "observed_seq") and isinstance(held, int) else placed(held)
                for name, held in value.items()}

    return {sink: [placed(row) for row in found] if sink.startswith(("governance:events", "state:.governance.sqlite")) else found
            for sink, found in rows.items()}


async def _named(door: Any, case: Case) -> Case:
    """The case with a page that it names as ``{"ref": <title>}`` or ``{"id": <title>}`` by that value.

    Every vault gives a page a new identity, so the case file cannot hold one. Python's own read of the title gives it.
    """
    page = case.args.get("page")
    if not isinstance(page, dict):
        return case
    (field, title), = page.items()
    reply = (await door.call("read_page", {"page": title})).reply
    return replace(case, args={**case.args, "page": reply[field]})


async def _continued(door: Any, case: Case, built: Sequence[tuple[str, Any, Any]]) -> Case:
    """The case with a `more` that it names as ``{"page": n}`` or ``{"built": true}`` by that search's continuation.

    A continuation carries the revision of the memory it was cut at, so the case file cannot hold one. ``{"page": n}``
    is the continuation that page n - 1 of the search returns now: of the case's own search, or of the one in ``"of"``.
    ``{"built": true}`` is the one that the last page of the same search returned while the fixture was built, before its
    last save: a step that continues a search (`fixtures.Continues`) is a page of that search.
    """
    more = case.args.get("more")
    if not isinstance(more, dict):
        return case
    asked = {name: value for name, value in case.args.items() if name != "more"}
    if more.get("built"):
        replies = [reply for tool, arguments, reply in built
                   if tool == case.tool and asked in (arguments, getattr(arguments, "arguments", None))]
        token = replies[-1].get("continuation") if replies and isinstance(replies[-1], dict) else None
    else:
        first, token = more.get("of", asked), None
        for _ in range(1, int(more["page"])):
            reply = (await door.call(case.tool, {**first, **({"more": token} if token else {})})).reply
            token = reply.get("continuation") if isinstance(reply, dict) else None
            if token is None:
                break
    if not isinstance(token, str):
        raise RuntimeError(f"case {case.id}: the search it continues returned no continuation")
    return replace(case, args={**asked, "more": token})


def _view(case: Case) -> str | None:
    """The read view that the case's request metadata selects, which the engine is asked under too."""
    from evermatter.governance import read_view

    return (case.meta or {}).get(read_view.META_KEY)


async def _serve_case(
    door: Any, engine: Any, recorder: Any, vault: Path, store: Path, case: Case,
) -> dict[str, Any]:
    from evermatter import episode_nudge

    from . import engine as engine_module
    from . import translate

    row: dict[str, Any] = {"id": case.id, "op": case.op, "fixture": case.fixture, "principal": case.principal,
                           "served": case.op in engine_module.SERVED}
    leaf: dict[str, Any] | None = None
    try:
        tool, arguments = translate.public_call(case)
        leaf = translate.leaf_arguments(tool, arguments)
        row["translated"] = {"tool": tool, "leaf": leaf}
    except translate.Refused as refusal:
        tool, arguments = case.tool, case.args
        row["translated"] = {"refused": {"code": refusal.code, "message": str(refusal)}}
    before = engine_module.revision(store)
    recorder.delta()
    # Each case is the first recall of its caller, whatever the cases before it asked.
    episode_nudge.reset_state()
    # The engine goes first: it writes nothing, and Python's read moves heat that the next ask would see. A recall's
    # receipt is the door's own.
    if leaf is None or engine is None or not row["served"]:
        row["engine"] = None
    elif not store.exists():
        row["engine"] = NO_STORE
    else:
        began = time.time()
        row["engine"] = (await engine.ask(
            case.op, leaf, lambda: door.call(tool, arguments, meta=case.meta), view=_view(case))).wire()
        row["engine"]["observed"] = (began, time.time())
    written = recorder.delta()
    started, began = time.perf_counter(), time.time()
    try:
        with _packets() as packets:
            outcome = await asyncio.wait_for(door.call(tool, arguments, meta=case.meta), PYTHON_CALL_SECONDS)
        row["python"] = {"observed": (began, time.time()), **outcome.envelope(), "intents": _from_its_own_start(recorder.delta(), written)}
        if packets and isinstance(outcome.reply, dict) and "omitted" in outcome.reply:
            # The engine's records name the pages of the whole packet.
            row["python"]["released"] = packets[-1]
    except Exception as error:  # noqa: BLE001 - a case the oracle cannot serve is a visible outcome, not a crash
        row["python"] = {"crash": f"{type(error).__name__}: {str(error)[:300]}", "intents": recorder.delta()}
    row["python"]["seconds"] = round(time.perf_counter() - started, 4)
    row["revision"] = {"before": before, "after": engine_module.revision(store)}
    if row["engine"] is not None:
        left = _carried_out(vault, row["engine"]["intents"], recorder)
        row["engine"]["intents"] = {sink: [*written.get(sink, ()), *left.get(sink, ())] for sink in {**written, **left}}
        paths = list(dict.fromkeys(record["path"] for record in row["engine"]["records"]))
        row["engine"]["refs"] = engine_module.references(
            vault, paths, row["python"].get("released", row["python"].get("reply"))) if paths else {}
    return row


async def run(arguments: argparse.Namespace) -> int:
    from evermatter import find, read_door, runtime_state, state_paths
    from evermatter.governance import policy

    from . import coordinator, fixtures, intents, serve

    work = Path(arguments.workdir)
    vault = Path(arguments.vault) if arguments.vault else work / "vault"
    environment.isolate(work, Path(arguments.state_root) if arguments.state_root else None, arguments.profile)
    cases = load(Path(arguments.cases), arguments.fixture)
    cases = [case for case in cases if arguments.fixture is None or case.fixture == arguments.fixture]
    if arguments.limit:
        cases = cases[: arguments.limit]
    # The worker of a service that runs a read door: it keeps its read gate and its shared marks here, and states each
    # save that it still owes. The door asks the engine only when it can read both. No door listens on the socket.
    runtime = work / "runtime"
    runtime.mkdir(mode=0o700, exist_ok=True)
    runtime_state.join(runtime)
    os.environ[read_door.CONTROL_ENV] = str(runtime / "no-door.sock")
    async with AsyncExitStack() as stack:
        generated_store = not arguments.vault and fixtures.FIXTURES[arguments.fixture].mode == fixtures.STORE
        if generated_store:
            stack.enter_context(coordinator.store_mode(work))
        layout = None if arguments.vault else fixtures.FIXTURES[arguments.fixture].layout
        door = await stack.enter_async_context(serve.Door(vault, initialise=not arguments.vault, layout=layout))
        if arguments.fixture and not arguments.vault:
            async def call(tool: str, step: dict[str, Any]) -> Any:
                if tool == "manage_memory":
                    await door.rest()  # the preview of a policy reads page files, and crashes on one that is being replaced
                return await door.call(tool, step)

            replies = await fixtures.build(call, arguments.fixture)
            built = [(tool, step, reply)
                     for (tool, step), reply in zip(fixtures.steps(arguments.fixture), replies, strict=True)]
        else:
            built = []
        warm = await door.warm()
        if not arguments.vault and not all(warm.values()):
            # Work that an earlier write left would look like something that a case wrote.
            raise SystemExit(f"the {arguments.fixture} vault did not come to rest: {warm}")
        if generated_store:
            await door.settle_names()
        if generated_store and any(case.op == "recall" for case in cases):
            await door.settle_recall()
        # Python shows a page's links as they are stored until a background pass has read the newest save.
        await asyncio.to_thread(find._get_query_resolver, vault)  # noqa: SLF001
        store = state_paths.vault_state_dir(vault) / "collections.sqlite"
        locations = environment.locations(work, Path(arguments.state_root) if arguments.state_root else None)
        recorder = intents.Recorder({
            "state": state_paths.vault_state_dir(vault), "log": locations.log_dir, "ledger": locations.ledger_dir,
            "governance": policy.governance_root(vault),
        })
        from . import engine as engine_module

        context = engine_module.Engine(Path(arguments.engine), vault) if arguments.engine else nullcontext()
        with context as engine, Path(arguments.out).open("w", encoding="utf-8") as out:
            if engine is not None:
                engine.list_folders()
            if engine is not None and any(case.op == "recall" for case in cases):
                await engine.settle_recall(lambda: door.call("recall_context", {"turn": "warm up"}))
            for case in cases:
                named = await _continued(door, await _named(door, case), built)
                result = await _serve_case(door, engine, recorder, vault, store, named)
                out.write(json.dumps(result, sort_keys=True, ensure_ascii=False) + "\n")
                out.flush()
    from evermatter import runtime_resources

    # The child's own high-water mark, in MiB: what a profile costs in memory. None where the host does not say.
    peak = runtime_resources.peak_rss_bytes()
    peak_mib = None if peak is None else round(peak / 1024**2)
    print(json.dumps({"fixture": arguments.fixture, "profile": arguments.profile, "cases": len(cases), "warm": warm,
                      "peak_rss_mib": peak_mib}))
    return 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="read_conformance child")
    parser.add_argument("--workdir", required=True)
    parser.add_argument("--cases", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--fixture")
    parser.add_argument("--vault")
    parser.add_argument("--state-root")
    parser.add_argument("--profile", choices=environment.PROFILES, default=environment.LEXICAL)
    parser.add_argument("--engine")
    parser.add_argument("--limit", type=int)
    return asyncio.run(run(parser.parse_args(argv)))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
