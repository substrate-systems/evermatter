"""The Rust read engine, started as the supervisor starts it and asked through the worker's own client.

The engine reads the collection store through a window that the worker grants. The read door's own function asks it
(`read_door_serve._ask`), one case at a time, so the frame here is the frame of a served read. This module reports the
engine's reply as the door would send it on, with its revision. A recall runs the whole served flow
(`read_door_serve._serve`), because the door adds more to the engine's packet than it does to any other reply: a
receipt, the served context, a log row, and the short form that the caller asked for. So does a lookup, whose reply the
surface still words with the public names of the calls and the pages.
"""

from __future__ import annotations

import asyncio
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from evermatter import (
    capabilities,
    command_surface,
    find,
    find_results,
    memory_refs,
    read_door,
    read_door_names,
    read_door_serve,
    read_door_state,
    read_engine_client,
    read_gate,
    reply_judge,
    reporting_detail,
    runtime_state,
    source_corrections,
    structured_collections,
)
from evermatter import vault as vault_module
from evermatter.collection_store import connection, schema
from evermatter.governance import principal
from evermatter.read_door_process import DOOR
from evermatter.vocabulary import instances, registry_specs

# The surface that serves the public tools: which spelling a reply uses for its links depends on it.
_PUBLIC = capabilities.ActiveSurfaceDescriptor(
    surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public")
# The commands whose reads the door gives to an engine, by the engine's name for the operation. It serves no other.
_COMMANDS = {op: SimpleNamespace(name=name) for name, (op, _) in read_door_serve._OPERATIONS.items()}  # noqa: SLF001
SERVED = frozenset(_COMMANDS)
_LOOKUPS = frozenset(op for op, command in _COMMANDS.items() if command.name in read_door.LOOKUPS)
# How long a case may take past the door's own bound: a loaded machine is not a difference between two replies.
SPARE_SECONDS = 5.0
GRANT_EPOCH = 1
START_BOUND_SECONDS = 10.0
STOP_BOUND_SECONDS = 5.0
# As much as the service tests give one. The engine keeps 128 MiB of it for its connections, and the rest for a search.
MEMORY_GRANT_BYTES = 256 << 20


def revision(store: Path) -> int | None:
    """The store's commit sequence, which is the revision the engine pins; None before the store exists."""
    if not store.exists():
        return None
    link = sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)
    try:
        row = link.execute("SELECT value FROM store_meta WHERE key = ?", (schema.META_COMMIT_SEQ,)).fetchone()
    finally:
        link.close()
    return None if row is None else int(row[0])


def references(vault: Path, paths: list[str], reply: Any) -> dict[str, list[str]]:
    """The values by which Python's ``reply`` can name each page when it leaves the path out.

    That is the index's reference, a collection's identity in the store, as a reference or by itself, the reference of a
    row of the collection, and each text of the reply with a link that Python resolves to the page. An overview names a
    file by its place below the folder, or by its name beside the folder's place. A reply about a registry names the
    owner's page of it by the registry's subject.
    """
    names = {path: [ref] if ref else [] for path, ref in memory_refs.ReferenceIndex(vault).refs_for_paths(paths).items()}
    with closing(sqlite3.connect(f"file:{connection.store_path(vault)}?mode=ro", uri=True, timeout=5)) as link:
        collections = {identity: path for path, identity in link.execute("SELECT manifest_path, collection_id FROM collections")
                       if path in paths}
    names |= {path: [memory_refs.memory_ref(identity), identity] for identity, path in collections.items()}
    resolver = find._get_query_resolver(vault)  # noqa: SLF001
    for text in dict.fromkeys(reply_judge._strings(reply)):  # noqa: SLF001
        if (row := structured_collections.parse_row_ref(text)) is not None and row[1] in collections:
            names[collections[row[1]]].append(text)
        for target in find_results.wikilink_targets(text):
            page, unresolved = vault_module.normalize_wikilink(target, vault, resolver=resolver)
            path = f"{page.partition('#')[0]}.md"
            if unresolved is None and path in names:
                names[path].append(text)
    if isinstance(reply, dict) and "tree" in reply:
        for told, name in read_door_names.named(reply, read_door_names.FORMS[read_door.FOLDER]):
            place = f"{told.under}{name}" if told is not None and told.what == read_door_names.BELOW.what else None
            path = f"{reply['root']}/{place}".lstrip("/")
            if place is not None and path in names:
                names[path] += [place, place.rpartition("/")[2]]
    subject = reply.get("subject") if isinstance(reply, dict) else None
    if isinstance(subject, str) and (spec := registry_specs().get(subject)) is not None:
        path = instances.selected_overlay(vault, spec)
        if path in names:
            names[path].append(subject)
    return names


@contextmanager
def _opened(vault: Path) -> Iterator[tuple[read_gate.Window, read_gate.Lease]]:
    """The window and the lease that a door reads under, or its ``Pass``.

    The process must have joined a runtime directory (`runtime_state.join`), where its worker keeps the read gate.
    """
    runtime = runtime_state.worker_directory()
    state = read_gate.read_state(runtime_state.vault_file(runtime_state.GATE_FILE, vault, runtime))
    if state is None:
        raise read_door_serve.Pass("gate_closed")
    lease = read_gate.Lease(1, read_gate.boot_clock() + 2 * SPARE_SECONDS, state.fencing_token)
    with read_gate.window(vault, runtime, lease) as window:
        if window is None:
            raise read_door_serve.Pass("gate_closed")
        yield window, lease


def _asked(vault: Path, op: str, leaf: dict[str, Any]) -> read_engine_client.EngineReply:
    """What the door gets from the engine for a call whose leaf arguments are ``leaf``, or the door's own ``Pass``."""
    attempt = read_door.Attempt(started=time.monotonic() + SPARE_SECONDS)
    with _opened(vault) as (window, lease):
        held = read_door_serve._Held(  # noqa: SLF001
            window, lease, read_engine_client.boundary_digest(vault), read_engine_client.governance_digest(vault),
            source_corrections.receipts_stamp(vault))
        return read_door_serve._ask(  # noqa: SLF001
            attempt, held, _COMMANDS[op], vault, leaf, time.monotonic())


@contextmanager
def _slot(
    vault: Path, _attempt: read_door.Attempt, *, long: bool,
) -> Iterator[tuple[read_gate.Window, read_gate.Lease]]:
    """What the door reads under, as ``read_door_serve._slot`` gives it to the door's process."""
    with _opened(vault) as (window, lease), mock.patch.object(DOOR, "link", SimpleNamespace(lease=lease)):
        yield window, lease


def _words(part: Any) -> Iterator[str]:
    """Each text in the arguments of a call."""
    if isinstance(part, str):
        yield part
    elif isinstance(part, (dict, list)):
        for value in part.values() if isinstance(part, dict) else part:
            yield from _words(value)


async def _called(
    client: read_engine_client.ReadEngineClient, op: str, call: Callable[[], Awaitable[Any]],
) -> tuple[read_engine_client.EngineReply, Any]:
    """What the engine said to ``call``, a call of the server's own tool, and what its client got, or the door's ``Pass``.

    For this call alone the server is a door's: the command goes through the door's dispatcher, so a recall and the pack
    of a deep search get what the server adds to them, and what the door logs names the caller.
    """
    command, workers, ask = _COMMANDS[op].name, read_door.command_dispatcher(), read_door_serve._ask  # noqa: SLF001
    budget_ms = read_door.budget_ms
    attempt, answers, failed, asking = read_door.Attempt(command=command), [], [], []

    def dispatch(asked: Any, *injected: Any, **arguments: Any) -> Any:
        if asked.name != command:
            return workers(asked, *injected, **arguments)
        asking.append(threading.get_ident())
        # It stays set after the reply: the server finishes a door's reply in another way than its own.
        read_door.ATTEMPT.set(attempt)
        try:
            return read_door_serve.dispatch(asked, *injected, **arguments)
        except Exception as error:
            failed.append(error)
            raise

    def kept(*given: Any) -> read_engine_client.EngineReply:
        answers.append(ask(*given))
        return answers[-1]

    replaced = {
        read_door: {"command_dispatcher": lambda: dispatch, "in_door": lambda: read_door.ATTEMPT.get() is not None,
                    "commands_in": lambda *_modes: (command,),
                    "budget_ms": lambda *given, **more: budget_ms(*given, **more) + int(SPARE_SECONDS * 1000)},
        read_door_serve: {"_slot": _slot, "_ask": kept, "RECEIPT_SECONDS": SPARE_SECONDS},
        # The server holds what a recall reads of the worker's state, so no copy of it is behind.
        read_door_state: {"current": lambda _link: True},
        # The engine for the call's thread alone: the store's own thread would grant it the store under another epoch.
        read_engine_client: {"client": lambda: client if threading.get_ident() in asking else None},
    }
    with ExitStack() as held:
        for module, values in replaced.items():
            held.enter_context(mock.patch.multiple(module, **values))
        outcome = await call()
    # What this reply told its caller once, Python's own reply to the same case tells again.
    attempt.take_back()
    if failed:
        raise failed[0]
    if not attempt.served:
        # The server refused the arguments before it asked anybody, as it does in each process, or it had no room for
        # what a recall must say.
        raise read_door_serve.Pass(attempt.reason)
    return replace(answers[0], intents=attempt.intents), outcome.reply


def sent_on(vault: Path, reply: Any) -> Any:
    """``reply`` with what the server adds to every reply after the read, whichever side served it."""
    reply = command_surface.with_store_block(reply, vault)
    if reporting_detail.is_outcome(reply):
        reply = reporting_detail.with_guidance(reply, reporting_detail.guidance(vault))
    return reply


@dataclass(frozen=True)
class Answer:
    """What the engine said to one case."""

    status: str
    reason: str | None
    reply: Any
    records: list[dict[str, Any]]
    intents: list[Any]
    revision: int | None
    timings: dict[str, float]

    def wire(self) -> dict[str, Any]:
        return {"status": self.status, "reason": self.reason, "reply": self.reply, "records": self.records,
                "intents": self.intents, "revision": self.revision, "timings": self.timings}


def _answered(answer: read_engine_client.EngineReply, reply: Any) -> Answer:
    return Answer(answer.status, answer.reason, reply, answer.records, answer.intents, answer.revision, answer.timings)


class Engine:
    """One engine process with its window open on one vault's store. Use as a context manager."""

    def __init__(self, binary: Path, vault: Path) -> None:
        self._binary = binary
        self._vault = vault
        self._runtime = Path(tempfile.mkdtemp(prefix="re-"))  # a Unix socket path is length-limited
        self._process: subprocess.Popen[bytes] | None = None
        self._client: read_engine_client.ReadEngineClient | None = None

    def __enter__(self) -> Engine:
        socket_path = self._runtime / read_engine_client.SOCKET_NAME
        self._process = subprocess.Popen(
            [str(self._binary), "--socket", str(socket_path), "--memory-grant-bytes", str(MEMORY_GRANT_BYTES),
             "--watch-stdin"],
            stdin=subprocess.PIPE,
        )
        deadline = time.monotonic() + START_BOUND_SECONDS
        while not socket_path.exists():
            if self._process.poll() is not None or time.monotonic() > deadline:
                self.__exit__(None, None, None)
                raise RuntimeError("the read engine did not start")
            time.sleep(0.01)
        self._client = read_engine_client.ReadEngineClient(socket_path)
        self._client.reopen_store(GRANT_EPOCH)
        return self

    async def settle_recall(self, call: Callable[[], Awaitable[Any]]) -> None:
        """Ask one recall until the engine holds what every recall reads, as a door does before it serves one."""
        until = time.monotonic() + START_BOUND_SECONDS
        while (await self.ask("recall", {}, call)).reason == "engine_warming":
            if time.monotonic() > until:
                raise SystemExit("the engine read no recall's index in time")
            await asyncio.sleep(0.2)

    async def ask(self, op: str, leaf: dict[str, Any], call: Callable[[], Awaitable[Any]]) -> Answer:
        """The engine's answer to the owner, the only caller whose reads the door gives to an engine.

        A recall, a lookup, and a search whose hits the door packs, are asked through ``call``, the server's own call of
        the tool. A lookup's record without a part stands for a page that decided something and that the reply need not
        name, so Python's reply cannot be asked for it. So does the page that the call itself names, such as the one that
        links are suggested for. The parity test of its operation compares those.
        """
        if op != "recall" and op not in _LOOKUPS and not leaf.get("deep"):
            return self._asked(op, leaf)
        try:
            answer, reply = await _called(self._client, op, call)
        except read_door_serve.Pass as passed:
            return Answer("fallback", passed.reason, None, [], [], None, {})
        if op in _LOOKUPS:
            named = set(_words(leaf))
            answer = replace(answer, records=[record for record in answer.records if record["path"] not in named
                                              and (record["fragment"] or record.get("whole"))])
        return _answered(answer, reply)

    def _asked(self, op: str, leaf: dict[str, Any]) -> Answer:
        asking = threading.get_ident()

        def client() -> read_engine_client.ReadEngineClient | None:
            """The engine for this thread alone: the store's own thread would grant it the store under another epoch."""
            return self._client if threading.get_ident() == asking else None

        with (principal.request_scope(principal.owner_principal(surface="mcp")),
              capabilities.active_surface(_PUBLIC),
              command_surface.rendering_scope(read_door_serve._tool(_COMMANDS[op].name)),  # noqa: SLF001
              mock.patch.object(read_engine_client, "client", client)):
            try:
                answer = _asked(self._vault, op, leaf)
            except read_door_serve.Pass as passed:
                return Answer("fallback", passed.reason, None, [], [], None, {})
            return _answered(answer, sent_on(self._vault, answer.reply))

    def __exit__(self, *exc: object) -> None:
        # The engine ends with its stdin; one that ignores that is killed so no process outlives the run.
        try:
            if self._client is not None:
                self._client.close_store(GRANT_EPOCH)
        finally:
            if self._process is not None:
                if self._process.stdin is not None:
                    self._process.stdin.close()
                try:
                    self._process.wait(timeout=STOP_BOUND_SECONDS)
                except subprocess.TimeoutExpired:
                    self._process.kill()
                    self._process.wait(timeout=STOP_BOUND_SECONDS)
            shutil.rmtree(self._runtime, ignore_errors=True)
