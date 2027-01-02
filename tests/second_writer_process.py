"""The processes of the second-writer proof: one that serves a store-mode vault, one that commits beside it.

Run as ``python second_writer_process.py ROLE ROOT``. Each reads JSON lines on stdin and answers one JSON
line each on stdout. ``serve`` is the service as a client meets it (the public door, its store thread and its
warm-up), with a save core registered. ``commit`` and ``derive`` stand in for that core: each holds the vault
boundary, opens its own write connection without a writer lease, commits through the maintained write path and
leaves the core's witness with each commit. ``derive`` writes the derived rows too, as the core does, and
``commit`` leaves their intents to the serving process, as a core that dies between two commits may.
``unmarked`` is ``derive`` without the witness: a process that nobody expects to write.
``watched`` is ``serve`` with every question to `store_meta` kept, for the step ``asked``.
``core`` makes one save under a token, as the door asks for it, and can be ended at one point of its transaction.
Where the environment names the engine's test binary (`write_conformance.planned.BINARY`), the core's own transaction
commits that save.
"""

from __future__ import annotations

import asyncio
import fcntl
import inspect
import json
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
from collections.abc import Awaitable, Callable, Iterator
from contextlib import closing, contextmanager, nullcontext, suppress
from functools import partial
from pathlib import Path
from typing import Any

REPOSITORY = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(REPOSITORY / "benchmarks"), str(REPOSITORY / "src")]

from hard_kill import kill_self  # noqa: E402
from read_conformance import environment, fixtures  # noqa: E402

LEASE = {
    "EVERMATTER_WRITER_LEASE_TOPOLOGY": "single-host", "EVERMATTER_WRITER_LEASE_VAULT_ID": "second-writer",
    "EVERMATTER_WRITER_LEASE_REPLICA_ID": "service", "EVERMATTER_WRITER_LEASE_TOKEN": "lease",
    "EVERMATTER_WRITER_LEASE_PREFERRED": "1", "EVERMATTER_WRITER_LEASE_TTL": "10",
}
SETTLE_SECONDS = 30.0


_CONFIDENTIAL = (
    "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Confidential pages\n"
    # An area that no registry names yet: the selector starts to select when one is registered.
    'paths: ["Patterns/**", "Knowledge Base/Notes/Boatyard/**"]\n'
)
_CEILING = (
    "governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\n"
    'scope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\naudience: external\nceiling: 1\n'
)
#: The conformance vault with a policy.
VAULT = (
    *fixtures.OPEN_PAGES, *fixtures.RECORDS,
    ("manage_memory", {"operation": "governance.propose", "arguments": {
        "intent": "Treat pattern and boatyard pages as confidential for the external audience",
        "documents": {"scopes/confidential.yaml": _CONFIDENTIAL, "rules/confidential.yaml": _CEILING},
        "selector_paths": ["Patterns/**"], "target_ceiling": 1, "duration": "standing",
    }}),
    ("manage_memory", lambda replies: {"operation": "governance.commit", "arguments": {
        "proposal_id": replies[-1]["diagnostics"]["proposal_id"],
    }}),
)


def answer(value: Any) -> None:
    os.write(REPLIES, json.dumps(value, default=str, ensure_ascii=False).encode() + b"\n")


def store_file(vault: Path) -> Path:
    from evermatter.collection_store import connection

    return connection.store_path(vault)


def rows(vault: Path, sql: str, *arguments: Any) -> list[tuple]:
    from evermatter.collection_store import connection

    with closing(connection.open_reader(store_file(vault), governed=False)) as reader:
        return reader.execute(sql, arguments).fetchall()


def intake(vault: Path, sql: str) -> list[tuple]:
    """Rows of the service's queue; none while the service, which makes the file before the table, has neither."""
    from evermatter import write_intake

    if not (path := write_intake.store_path(vault)).exists():
        return []
    with closing(sqlite3.connect(path)) as held:
        has_table = held.execute("SELECT 1 FROM sqlite_master WHERE name = 'intake'").fetchone()
        return held.execute(sql).fetchall() if has_table else []


def swept(vault: Path) -> int:
    """How many claims of dead processes the sweep of `write_intake_sweep` ended."""
    return len(intake(vault, "SELECT 1 FROM intake WHERE json_extract(outcome, '$.swept')"))


def queue_states(vault: Path) -> list[str]:
    """What the service says of each save that it queued, and of each that its start ended for a dead process.

    ``reply lost`` is a save that it calls failed and says is in the store: it landed, and the reply that could name a
    part that it left out is gone. Any other ``failed`` says that nothing was saved, or that nobody knows."""
    # The queue says that it landed in the row's error, and a start of the service in its outcome.
    landed = "1 IN (json_extract(error, '$.committed'), json_extract(outcome, '$.committed'))"
    word = f"iif(state = 'failed' AND error_code = 'SAVE_INCOMPLETE' AND {landed}, 'reply lost', state)"
    return [state for (state,) in intake(vault, f"SELECT {word} FROM intake ORDER BY seq")]


async def queue(vault: Path, call: Callable[[], Awaitable[Any]]) -> Any:
    """The answer to a call that finds the store busy. The queue makes no turn of its own until the step ``drain``.

    Only a process whose queue runs takes a busy save in, so it runs for this call, and finds nothing to do."""
    from evermatter import write_intake, writer_lease

    head, write_intake._claim_head = write_intake._claim_head, lambda _vault: None
    try:
        with writer_lease.get_manager()._mutation_coordinator_for(vault).lock_path.open("rb+") as boundary:
            fcntl.flock(boundary, fcntl.LOCK_EX)
            await asyncio.to_thread(write_intake.start, vault)
            reply = await call()
            await asyncio.to_thread(write_intake.stop, vault)
    finally:
        write_intake._claim_head = head
    return reply


#: Cleared from the start of a serving process until its start-up has run the warm turn.
STARTED = threading.Event()
STARTED.set()


def watch_start() -> None:
    """Clear `STARTED` until the start-up's warm turn has run.

    A timer starts it seconds after the door opens. It folds the newest pages into the recall index, so in the
    middle of a save it changes what the save's advice counts, and no process that serves for a while has one."""
    from evermatter import server_runtime

    warm = server_runtime._warm_request_path
    STARTED.clear()

    def warmed(vault: Path) -> None:
        try:
            warm(vault)
        finally:
            STARTED.set()

    server_runtime._warm_request_path = warmed


def settled(vault: Path, seconds: float) -> bool:
    """Whether the serving process ended its background work on the store within ``seconds``: every intent and
    the registries' rows derived, every page's file written, no build of its recall index pending, no pass over the
    words and the names of its rows due, and its start-up done.

    Such a pass begins two seconds after a commit, and until then an answer says that it did not check the names in full.
    A service that never asks for the pass has none due, so its answers still say so in a comparison."""
    from evermatter import working_set_runtime
    from evermatter.vault_store import read, rederive

    def passes_due() -> bool:
        # A release from before one of the two indexes has no such module.
        indexes = filter(None, (sys.modules.get(f"evermatter.{name}") for name in ("record_word_index", "row_name_index")))
        served = [index._runner.served.get(vault.resolve()) for index in indexes]
        return any(passes is not None and (passes.asked is not None or passes.thread is not None) for passes in served)

    def busy() -> bool:
        state = read.readiness(vault)
        slot = vault.absolute()
        return bool(state.derived_pending or state.registry != rederive.CURRENT
                    or slot in working_set_runtime._PENDING or slot in working_set_runtime._BUILDS
                    or not STARTED.is_set() or passes_due()
                    or rows(vault, "SELECT 1 FROM store_projection_queue LIMIT 1"))

    deadline = time.monotonic() + seconds
    while busy():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.05)
    return True


def named(vault: Path, reply: dict[str, Any]) -> dict[str, Any]:
    """A save's envelope with its page named as the door names it once the page's file is written.

    The door reads the title and the id from the file, so a reply that beats the file keeps the path."""
    from evermatter import page_names

    body = reply.get("reply")
    if isinstance(body, dict) and isinstance(body.get("path"), str) and "after_hash" in body:
        settled(vault, SETTLE_SECONDS)
        return {**reply, "reply": page_names.name_released_reply(vault, body)}
    return reply


def row_state(vault: Path, arguments: dict[str, Any], *, plans: bool = False) -> dict[str, Any]:
    """What the worker states of the vault with a save of a row, or with ``plans`` of a plan item."""
    from evermatter import capabilities, save_state_records
    from evermatter.governance.principal import owner_principal, request_scope

    surface = capabilities.ActiveSurfaceDescriptor(
        surface="mcp", profile="product", tier2_enabled=True, product_commands=(), tool_shape="public")
    with request_scope(owner_principal(surface="mcp")), capabilities.active_surface(surface):
        return save_state_records.state(vault, plans=plans, call=arguments)


def files_before_advice(vault: Path) -> None:
    """Hold a save's advice until its page's file is written, which a busy machine may do only after the reply.

    The advice reads the page from its file and says nothing without one."""
    from evermatter import vocabulary_delivery

    work = vocabulary_delivery._carrier_work

    def waited(*arguments: Any) -> Any:
        ends = time.monotonic() + 5
        while rows(vault, "SELECT 1 FROM store_projection_queue LIMIT 1") and time.monotonic() < ends:
            time.sleep(0.02)
        return work(*arguments)

    vocabulary_delivery._carrier_work = waited


#: What this process's connections ran, each with its thread and its values, in the role ``watched``.
RAN: list[tuple[int, str]] = []
_SAVES = ("INSERT INTO store_audit", "INSERT INTO txns")
_ASKED = re.compile(r"\bkey\s*(?:=|[<>]=?|LIKE|IN)\s*\(?\s*((?:'(?:[^']|'')*'[\s,]*)+)", re.IGNORECASE)


def watch_statements() -> None:
    connect = sqlite3.connect

    def ran(sql: str) -> None:
        if "store_meta" in sql or sql == "COMMIT" or sql.startswith(_SAVES):
            RAN.append((threading.get_ident(), sql))

    def watched(*arguments: Any, **options: Any) -> sqlite3.Connection:
        made = connect(*arguments, **options)
        made.set_trace_callback(ran)
        return made

    sqlite3.connect = watched


def keys_asked() -> list[str]:
    """The keys of `store_meta` that the thread which saved asked for, up to the save's COMMIT. None without a save."""
    first, thread = next(((at, thread) for at, (thread, sql) in enumerate(RAN) if sql.startswith(_SAVES)), (0, None))
    last = next((at for at, ran in enumerate(RAN) if at > first and ran == (thread, "COMMIT")), 0)
    asked = [sql for asker, sql in RAN[:last] if asker == thread and not sql.startswith(("INSERT", "UPDATE", "DELETE"))]
    return sorted({key.replace("''", "'") for sql in asked for keys in _ASKED.findall(sql)
                   for key in re.findall(r"'((?:[^']|'')*)'", keys)})


def outside_call(vault: Path, name: str, arguments: dict[str, Any]) -> Any:
    """One read as the external audience: a command through the dispatcher that every surface shares, or the
    release of a ``text`` that a prompt or a resource renders."""
    from evermatter import commands, writer_lease
    from evermatter.cli_ops import OpError
    from evermatter.governance import egress
    from evermatter.governance.principal import RequestPrincipal, request_scope

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp")):
        if name == "text":
            return egress.postfilter(name, arguments["text"], vault)
        command = next(command for command in commands.product_commands_for("mcp") if command.name == name)
        try:
            return writer_lease.invoke_command(command, vault, **arguments)
        except (OpError, ValueError) as error:  # the dispatcher's two refusals, as a surface renders them
            return {"refused": str(error)}


class Core:
    """The save core as the door holds it: a child of this process, or the other process of the proof."""

    child: subprocess.Popen | None = None

    def close(self) -> None:
        """It holds no connection between two steps."""

    def kill(self) -> None:
        if self.child is not None:
            self.child.kill()
            self.child.wait()

    def save(self, workdir: Path, *request: Any) -> Any:
        """Ask a new core for one save. What it says before it stops for `go`, or the code it died with."""
        self.vault = workdir / "vault"
        self.child = subprocess.Popen(
            [sys.executable, __file__, "core", str(workdir)], text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        return self.tell(request)

    def tell(self, line: Any) -> Any:
        assert self.child is not None and self.child.stdin is not None and self.child.stdout is not None
        with suppress(BrokenPipeError):  # it was killed while it waited
            self.child.stdin.write(json.dumps(line) + "\n")
            self.child.stdin.flush()
        said = self.child.stdout.readline()
        if not said:
            return {"died": self.child.wait()}
        answered = json.loads(said)
        if isinstance(answered, dict) and answered.get("op") == "confirm":
            return self.tell(self.placed(answered))
        return answered

    def placed(self, question: dict[str, Any]) -> dict[str, Any]:
        """The service's own answer to the core that asks for the names of its files."""
        from evermatter import save_place, save_protocol

        return save_protocol._confirmed(question, lambda _token: question["governance"], partial(save_place.place, self.vault, []))


def register_core(vault: Path, core: Core) -> None:
    try:
        from evermatter import save_door, save_route
    except ImportError:
        return  # a release from before the save core, which the proof also runs against
    from evermatter.collection_store import connection

    save_route._OPEN = tuple(save_route.commands())  # the commands that a release still keeps in the service too
    save_route.not_ready = dict  # and the operations that the daily audit has no rule for
    save_route._ACCEPTED.pop("manage_memory_file", None)  # and the kinds of change to a file that it still leaves to Python
    os.environ["EVERMATTER_SAVE_AUDIT"] = "on"

    # The proof is about caches. Its two processes write in turn, so the damage that the check prevents cannot occur.
    connection.wal_reset_fixed = lambda *_version: True
    save_door.serve(vault, core)


def leave_witness() -> None:
    """Make each transaction of this process leave the core's three rows, by the test that `write.commit` has."""
    from evermatter.collection_store import connection

    begin = connection.WriterConnection.transaction
    revision = "SELECT revision FROM store_mode WHERE id = 1"

    @contextmanager
    def witnessed(self: Any, *, collection_free: bool = False, **options: Any) -> Iterator[Any]:
        with begin(self, collection_free=collection_free, **options) as tx:
            before, (found,) = tx.total_changes, tx.execute(revision).fetchone()
            yield tx
            if tx.total_changes == before:
                return
            left = dict(tx.execute("SELECT key, value FROM store_meta WHERE key IN ('core.commits', 'core.revisions')"))
            made = 1 + int(left.get("core.commits", "0"))
            moved = int(left.get("core.revisions", "0")) + (tx.execute(revision).fetchone()[0] != found)
            for key, value in {"core.commits": made, "core.revisions": moved,
                               **({} if collection_free else {"core.mixed": made})}.items():
                tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?) "
                           "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, str(value)))

    connection.WriterConnection.transaction = witnessed


def end_at(point: str, reached: Any = kill_self) -> None:
    """Call ``reached`` where the save of a token here gets to ``point`` of its transaction: ``before`` its outcome
    row, ``after`` it, ``whole`` with every statement made, or ``committed``. ``settled`` is where a token that a dead
    core left has its answer from the store."""
    from evermatter import save_settle, writer_lease
    from evermatter.collection_store import connection

    if point == "settled":
        settle = save_settle.settle

        def settling(*arguments: Any) -> Any:
            found = settle(*arguments)
            reached()
            return found

        save_settle.settle = settling
        return
    turn, begin = save_settle.turn, connection.WriterConnection.transaction
    turned: list[bool] = []

    def turning(tx: Any, *, requested: bool = False) -> None:
        own = save_settle._SERVING.get() is not None and (requested or not writer_lease.in_mutation_step())
        if own and point == "before":
            reached()
        turn(tx, requested=requested)
        turned.append(own)
        if own and point == "after":
            reached()

    @contextmanager
    def ending(self: Any, **options: Any) -> Iterator[Any]:
        turned.clear()
        with begin(self, **options) as tx:
            yield tx
            if any(turned) and point == "whole":
                reached()
        if any(turned) and point == "committed":
            reached()

    save_settle.turn, connection.WriterConnection.transaction = turning, ending


def _become_the_engine(
    vault: Path, point: str, token: str, call: list[Any], terminal: dict[str, Any],
) -> Callable[[], None] | None:
    """Turn this process into the engine at the save's commit, with the plan that was made here. The engine plans a row
    itself, so for one this gives the function that does so in place of Python's save.

    The exec closes this process's locks. Its record of the boundary's holder stays, as a holder that dies leaves it.
    Three calls name no point. ``unkept`` is a plan without the entry that keeps the old text, ``unplaced`` one without
    the places of its pages, and ``unconfirmed`` a save under a coordinator's lease whose worker does not answer the
    engine's question.
    """
    from write_conformance import planned

    from evermatter import mutation_lock, save_protocol, save_route, write_intake, writer_lease
    from evermatter.collection_store import connection
    from evermatter.vault_store import write

    manager = writer_lease.get_manager()
    files = manager._mutation_coordinator_for(vault)
    boundary = save_protocol.Boundary(
        lock=files.lock_path, waiters=mutation_lock._waiters_lock_path(files.lock_path), holder=files.metadata_path,
        generation=writer_lease._commit_generation_path(manager.config.state_dir, vault),
    ).frame()
    private = vault.parent / f"core-{token}"
    private.mkdir(mode=0o700)

    def become(conn: sqlite3.Connection, change: Any, **row: Any) -> None:
        plan = planned.plan(vault, conn, change)
        if point == "unkept":
            plan["writes"] = [each for each in plan["writes"] if each["kind"] != "history"]
        if point == "unplaced":
            plan["inputs"]["places"]["paths"] = {}
        save = {"token": token, "command": call[0], "args": call[1], "point": point, "terminal": terminal, **row}
        frame = planned.frame(store_file(vault), conn, plan, boundary, private, save=save)
        frame["grant"]["coordinated"] = point == "unconfirmed"
        arguments, env = planned.command(frame, private, REPLIES)
        os.set_inheritable(REPLIES, True)
        os.execve(arguments[0], arguments, env)

    def commit_row() -> None:
        given = save_protocol.Given.here(request_id=token, receipt_id=None, idempotency_key=call[2])
        row = {"tool": call[0], "args": call[1], "given": vars(given),
               "state": row_state(vault, call[1], plans="plans" in save_route._PORTED[call[0]])}
        with closing(connection.open_reader(store_file(vault), governed=False)) as conn:
            write_intake.mark_replay_reached_commit()  # as `save_route` does before it asks the core
            # The frame has to hold a plan of a page too. With a ``row`` the engine reads nothing of it.
            unread = write.StoreChange(write.Origin.GOVERNED, "governed write: a row", puts=(write.PagePut("Insights/Unread.md", b"Unread.\n"),))
            become(conn, unread, row=row, again=True)

    if "record" in save_route._PORTED.get(call[0], ()):
        return commit_row
    write.commit = lambda writer, change, **_options: become(writer.connection, change)
    return None


def core(workdir: Path) -> None:
    """One save as the save core makes it, up to ``point``.

    The door's part comes first: its claim with the token. ``late`` stops before the core takes the boundary and
    ``held`` after its insert, each until its parent says to go on. The other points of `end_at` end the process.
    The role ``turn`` is the queue's turn, which brings the save that the service queued for ``call``.
    """
    from evermatter import mutation_terminal, save_settle, writer_lease

    role, point, token, replies, *call = json.loads(sys.stdin.readline())
    manager = writer_lease.get_manager()
    vault = workdir / "vault"
    engine = bool(os.environ.get("EVERMATTER_SAVE_TEST_BINARY"))
    commit_row: Callable[[], None] | None = None

    def stop() -> None:
        answer(point)
        sys.stdin.readline()

    def insert(tx: Any, *, requested: bool = False) -> None:
        if save_settle._SERVING.get() is None or writer_lease.in_mutation_step() and not requested:
            return
        tx.execute("INSERT INTO store_meta(key, value) VALUES (?, 'saved')", (save_settle.OUTCOME + token,))
        if replies:
            kept = {"terminal": terminal(), "intents": []}
            tx.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (save_settle.RESULT + token, json.dumps(kept)))

    def terminal() -> dict[str, Any]:
        return mutation_terminal.committed_terminal(replies, request_id=token, receipt_id=None, idempotency_key=None)

    def run(self: Any, key: str, digest: str, operation: Any, **_hooks: Any) -> Any:
        assert save_settle.claim(self, key, digest, token), "the save has a claim already"
        if point == "late" and not engine:
            stop()
        with manager.mutation_guard(vault, operation="second_writer"), save_settle.serving(token):
            return operation() if commit_row is None else commit_row()

    save_settle.turn = insert
    writer_lease.IdempotencyStore.run = run
    if engine:
        commit_row = _become_the_engine(vault, point, token, call, terminal() if replies else {})
    elif point == "held":
        end_at("after", stop)
    elif point != "late":
        end_at(point)
    try:
        commit(workdir, derives=True, steps=[["turn"] if role == "turn" else ["call", *call]], guarded=False)
    except Exception:  # noqa: BLE001 - the parent reads how a core that came too late ended, with each cause
        answer({"refused": traceback.format_exc(limit=0)})


async def serve(root: Path, build: bool) -> None:
    from read_conformance import serve as door_module

    from evermatter import command_surface, write_intake, writer_lease
    from evermatter.collection_store import capability

    capability.RELEASED = capability.RELEASED | {capability.VAULT_STORE_DEFAULT_V1}
    vault = root / "vault"
    if not build:
        watch_start()
    async with door_module.Door(vault, initialise=build) as door:
        if build:
            fixtures.FIXTURES["second_writer"] = fixtures.Fixture(lambda _at: VAULT, fixtures.STORE)
            await fixtures.build(door.call, "second_writer")
        ready = await door.warm()
        beside = Core()
        if not build:
            await asyncio.to_thread(register_core, vault, beside)
            files_before_advice(vault)
        answer({"ready": ready})
        while line := await asyncio.to_thread(sys.stdin.readline):
            step = json.loads(line)
            kind = step[0]
            if kind == "call":
                meta = {command_surface.MCP_IDEMPOTENCY_META_KEY: step[3]} if step[3:] else None
                reply = (await door.call(step[1], step[2], meta=meta)).envelope()
                answer(await asyncio.to_thread(named, vault, reply))
            elif kind == "asked":
                RAN.clear()
                meta = {command_surface.MCP_IDEMPOTENCY_META_KEY: step[3]}
                reply = (await door.call(step[1], step[2], meta=meta)).envelope()
                answer({**reply, "keys": keys_asked()})
            elif kind == "outside":
                answer(await asyncio.to_thread(outside_call, vault, step[1], step[2]))
            elif kind == "settle":
                answer(await asyncio.to_thread(settled, vault, SETTLE_SECONDS))
            elif kind == "rows":
                answer(rows(vault, *step[1:]))
            elif kind == "row state":
                answer(await asyncio.to_thread(row_state, vault, step[1]))
            elif kind == "claims":
                answer(str(writer_lease.get_manager().idempotency.path))
            elif kind == "swept":
                answer(swept(vault))
            elif kind == "states":
                answer(queue_states(vault))
            elif kind == "queue":
                meta = {command_surface.MCP_IDEMPOTENCY_META_KEY: step[3]}
                answer((await queue(vault, partial(door.call, step[1], step[2], meta=meta))).envelope())
            elif kind == "drain":
                answer(bool(await asyncio.to_thread(write_intake.start, vault)))
            elif kind in ("core", "turn"):
                answer(await asyncio.to_thread(beside.save, root, *step))
            elif kind == "go":
                answer(await asyncio.to_thread(beside.tell, "go"))
            elif kind == "end at":
                end_at(step[1])
                answer(True)
            else:
                raise SystemExit(f"unknown step {step!r}")
    manager = writer_lease._MANAGERS.pop(writer_lease.LeaseConfig.from_env(), None)
    if manager is not None:
        manager.close()


def commit(root: Path, derives: bool, steps: Any = None, guarded: bool = True, marks: bool = True) -> None:
    from evermatter import commands, layout, public_surface, schema, write_intake, writer_lease
    from evermatter.collection_store import connection, preview
    from evermatter.collection_store.writer import CollectionWriter
    from evermatter.governance.principal import owner_principal, request_scope
    from evermatter.vault_store import derivation, write

    if not derives:
        derivation.committed = lambda *_arguments: None
    if marks:
        leave_witness()
    vault = root / "vault"
    layout.bind(vault)
    manager = writer_lease.get_manager()
    surface, available = public_surface.public_surface(), commands.product_commands_for("mcp")
    replies: list[Any] = []
    for step in steps or map(json.loads, sys.stdin):
        with (
            connection.open_writer(store_file(vault), lease_check=lambda: True) as handle,
            manager.mutation_guard(vault, operation="second_writer") if guarded else nullcontext(),
        ):
            if step[0] == "call":
                if step[2].get("arguments", {}).get("proposal_id") == "$proposal":
                    step[2]["arguments"]["proposal_id"] = replies[-1]["diagnostics"]["proposal_id"]
                command, leaf = surface.resolve(step[1], step[2], available, strict=True, passthrough=frozenset())
                injected = (vault, schema.load_source_schema(vault)) if command.needs_schema else (vault,)
                owner = owner_principal(surface="mcp")
                retry = {}
                if step[3:]:
                    retry = {"idempotency_key": step[3], "idempotency_principal_scope": owner.audience_id}
                    # A claim's digest covers every argument that the tool publishes, as FastMCP fills them in.
                    published = list(inspect.signature(command.leaf).parameters.values())[len(injected):]
                    leaf = {**{argument.name: argument.default for argument in published
                               if argument.kind is not argument.VAR_KEYWORD}, **leaf}
                with preview.preview_store(vault, handle, production=True), request_scope(owner):
                    reply = writer_lease.invoke_command(command, *injected, **retry, **leaf)
                    replies.append(json.loads(json.dumps(reply, default=str)))
                    answer(replies[-1])
            elif step[0] == "turn":
                while not isinstance(claim := write_intake._claim_head(vault), write_intake._Claim):
                    time.sleep(0.1)  # the save waits after the turn that found the store busy
                with preview.preview_store(vault, handle, production=True):
                    write_intake._apply_in_context(vault, claim)
                with closing(sqlite3.connect(write_intake.store_path(vault))) as kept:
                    ended = kept.execute("SELECT state, error_code, outcome FROM intake WHERE id = ?", (claim.id,)).fetchone()
                answer({"ended": ended})
            elif step[0] == "put":
                write.commit(CollectionWriter(vault, handle), write.StoreChange(
                    write.Origin.GOVERNED, "second writer", puts=(write.PagePut(step[1], step[2].encode()),)))
                answer(True)
            elif step[0] == "file":
                (vault / step[1]).write_text(step[2], encoding="utf-8")
                answer(True)
            else:
                raise SystemExit(f"unknown step {step!r}")


if __name__ == "__main__":
    # The product may print: only `answer` writes to the reply stream.
    REPLIES = os.dup(1)
    os.dup2(2, 1)
    role, workdir = sys.argv[1], Path(sys.argv[2])
    environment.isolate(workdir)
    os.environ["EVERMATTER_VAULT_PATH"] = str(workdir / "vault")
    # Both are processes of one replica, as the save core works under its worker's grant.
    os.environ.update({**LEASE, "EVERMATTER_WRITER_LEASE_URL": os.environ["SECOND_WRITER_COORDINATOR"]})
    if role in ("commit", "derive", "unmarked"):
        commit(workdir, derives=role != "commit", marks=role != "unmarked")
    elif role == "core":
        core(workdir)
    else:
        if role == "watched":
            watch_statements()
        asyncio.run(serve(workdir, build=role == "build"))
