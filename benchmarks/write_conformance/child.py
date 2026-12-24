"""One process of a run: it builds a fixture, or it serves one twin's cases and records what each step stored.

The process holds its clock and ids still before it imports the product, isolates its state, stops the timers that
write to the store without a save, and fixes the order of a save's own work. After each call it waits until the store
owes no derived row and no file moves any more, and only then reads the store. Exiting ends every thread and service
that it started.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pickle
import sqlite3
import sys
import tempfile
import threading
import time
import traceback
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack, asynccontextmanager, closing
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import histories
from .cases import BY_ID, OUTSIDE, READ, SAVED, Case, Row, Step, plans, saves
from .order import Order
from .sources import Mint, Sources

CALL_SECONDS = 120.0
# As long as the read referee waits, because a loaded machine lets go of the vault boundary late.
QUIET_SECONDS = 180.0
# A server that starts on a copy of a real store first looks at every file of its record collections.
OPENING_SECONDS = 900.0
_LOOK_SECONDS = 0.1
# Longer than the store thread's idle wait below, so work that a save left behind has started by then.
_QUIET_LOOKS = 5
#: A case begins after a pause without saves, for which Python has a reminder (`capture_sweep`), and so does each step of
#: it after that many others.
PAUSE_EVERY = 5


class NotQuiet(RuntimeError):
    """The store still moves after the bound: the image would be a matter of timing."""


def _set_up(work: Path, state_root: Path | None, *, resident: bool) -> None:
    """Point every product location at ``work``, and give a save the time that a busy machine needs.

    Python makes a collection within the save's time limit, and answers `pending` once its copy of the store does not fit
    into it. That answer says how busy the machine was, and not what the save does. A server that ends hands its store over
    within the same limit, and a copy of the store that is cut off can never be finished.
    """
    from read_conformance import environment

    environment.isolate(work, state_root, resident=resident)
    os.environ["EVERMATTER_MUTATION_TIMEOUT"] = str(QUIET_SECONDS)


@asynccontextmanager
async def _served(
    work: Path, vault: Path, state_root: Path | None, order: Order, *, build: bool, layout: str | None = None,
    watch: Any = None, resident: bool = False,
) -> AsyncIterator[Any]:
    from read_conformance import coordinator, serve

    _set_up(work, state_root, resident=resident)
    async with AsyncExitStack() as stack:
        stack.enter_context(coordinator.store_mode(work))
        if not build:
            coordinator.stop_publishing()  # a built vault goes on publishing until `Door.warm`
        order.install()
        if watch:
            watch.install()
        yield await stack.enter_async_context(serve.Door(vault, initialise=build, layout=layout))


def _places(work: Path, vault: Path) -> tuple[dict[str, Path], Path]:
    from read_conformance import environment

    from evermatter import state_paths
    from evermatter.collection_store import connection

    return {
        "vault": vault, "state": state_paths.vault_state_dir(vault), "log": environment.locations(work).log_dir,
        "lease": work / "leases",
    }, connection.store_path(vault)


def _look_at_views(vault: Path) -> None:
    """Ask the store thread for one full pass over the files of the record collections.

    When it starts, it publishes views and looks at their files in turns that end by time, so a view that it published
    last may stay without its file's identity until the next full pass. `coordinator.store_mode` has put that one off.
    """
    from evermatter.collection_store import runtime

    thread = runtime._SERVERS[vault.resolve()]
    with thread._condition:
        thread._view_census_needed = True
        thread._condition.notify_all()


def _announce_views(store: Path, vault: Path) -> bool:
    """Tell the store thread, as the service's watcher does, of each view that has another file than the one that it last
    looked at. Returns whether there was one.

    A view that the thread published last is without its file's identity until then, or it keeps the one of the file before.
    """
    from evermatter.collection_store import edit_back, runtime

    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True, timeout=5)) as conn:
        held = conn.execute("SELECT path, kind, stat_identity FROM projection_state WHERE state = 'current'").fetchall()
    found = False
    for path, kind, identity in held:
        if kind not in edit_back.OBSERVED_KINDS:
            continue  # the thread never looks at these
        try:
            file = (vault / path).stat()
        except OSError:
            continue  # a view without a file has none to look at
        if identity != f"{file.st_dev}:{file.st_ino}:{file.st_size}:{file.st_mtime_ns}":
            runtime.notify_view_change(vault, path)
            found = True
    return found


def _owed(store: Path, vault: Path, order: Order) -> dict[str, int]:
    """What the store still has to do, with the vocabulary recovery, whose turn this harness gives."""
    from read_conformance import coordinator

    recovery = {"vocabulary recovery": 1} if order.owed() else {}
    return {**coordinator.owed(store, vault), **recovery}


async def _quiet(camera: Any, store: Path, vault: Path, order: Order, seconds: float = QUIET_SECONDS) -> None:
    deadline = time.monotonic() + seconds
    looks, last = 0, None
    while looks < _QUIET_LOOKS:
        owed = await asyncio.to_thread(_owed, store, vault, order)
        seen = camera.signs()
        looks = looks + 1 if not owed and seen == last else 0
        if time.monotonic() > deadline:
            moved = [label for label, sign in seen.items() if (last or {}).get(label) != sign]
            raise NotQuiet(f"after {seconds:.0f} s the store owes {owed} and these files move: {moved[:5]}")
        last = seen
        await asyncio.sleep(_LOOK_SECONDS)


def _titles_at_hand(vault: Path, bring_up: bool = True, left: Any = None) -> tuple[bool, Any]:
    """Bring Python's title index up to the store before a step. Returns whether the step before had left it behind.

    Every commit leaves the index behind, and its next reader builds it again. A save that comes before that reader
    warns `title_check_unavailable` and takes its file name from the folder alone. The core reads the titles in the
    store, so it answers as Python does with an index: a save of its own finds the index as the store left it, which is
    not to ``bring_up``. The state of the store is then returned too, and is ``left`` before the next step: a step that
    commits nothing leaves behind no index that was behind already. The build corrects no cache that followed the core's
    commits: it copies the maps of the corpus that followed, or reads the store's rows, as the next reader would.
    """
    from evermatter import find
    from evermatter.vault_store import read

    # A build that the last step started may end before or after this look.
    if not find.await_recall_resolver_warm(CALL_SECONDS):
        raise NotQuiet("a build of the link or title index still runs")
    behind, state = find.borrow_query_resolver(vault, schedule_rebuild=False) is None, read.scope_triple(vault, "vault")
    if behind and bring_up and find.await_query_resolver_build(vault, CALL_SECONDS) is None:
        raise NotQuiet("Python's title index did not come up to the store, so a save would be judged without it")
    return behind and state != left, None if bring_up else state


def _proofs(store: Path) -> dict[str, Any]:
    """What the store says about itself: SQLite's own check and Python's verifier over the record chain."""
    from evermatter.collection_store import chain
    from evermatter.collection_store.native_operands import FileRole, register_native_operands
    from evermatter.stored_rows import reader

    with closing(reader(store)) as conn:
        # SQLite's check computes every index, and that of a collection's declared index calls this function.
        register_native_operands(conn, databases={FileRole.STORE: "main"})
        return {
            "integrity": [row[0] for row in conn.execute("PRAGMA integrity_check")],
            "chain": list(chain.verify_store_chain(conn)),
        }


def answered(step: Step, error: bool, reply: Any) -> str:
    """What the reply says happened: `SAVED`, `READ`, or the refusal's code."""
    refusal = reply.get("error") if isinstance(reply, dict) else None
    if isinstance(refusal, dict):
        return str(refusal.get("code"))
    if error or refusal:
        # Python gives some refusals as the text of an error, with the code in it.
        return step.expect if repr(step.expect) in str(reply) else f"error: {str(reply)[:200]}"
    return READ if step.expect == READ else SAVED


def _stored_mints(mints: list[Mint], changed: dict[Any, Any]) -> list[Mint]:
    """The random values that this step stored, as they were drawn: what a core has to be given to store the same."""
    kept = b"\n".join(
        value if isinstance(value, bytes) else str(value).encode()
        for row in changed.values() if row is not None for value in row
    )
    found = []
    for mint in mints:
        shapes = [mint.value, mint.value.hex().encode()]
        if len(mint.value) == 16:
            shapes += [str(uuid.UUID(bytes=mint.value)).encode(), shapes[1][:24]]  # the last is a row's transition
        if len(mint.value) >= 4 and any(shape in kept for shape in shapes):
            found.append(mint)
    return found


def _in_turn(step: Step, mints: list[Mint]) -> list[Mint]:
    """The values in the order in which a core takes them: those of a view last, after another writer's row.

    The store thread writes the view of such a row before Python's save or after it, as it finds the time. The core would
    else take the id of a view for the page that it saves.
    """
    if not any(isinstance(edit, Row) for edit in step.meanwhile):
        return mints
    return sorted(mints, key=lambda mint: mint.site.startswith("collection_store.views."))


def _asked(at: Any, step: Step, replies: list[Any]) -> Any:
    """What ``step`` sends. An earlier step that went wrong is named with its reply, which no log of the twin holds."""
    if not callable(step.arguments):
        return step.arguments
    try:
        return step.arguments(replies)
    except (IndexError, KeyError, TypeError) as absent:
        said = [f"{json.dumps(reply, default=str):.300}" for reply in replies]
        raise LookupError(f"{at.case}#{at.step} asks an earlier reply for {absent}: {said}") from None


async def _build(work: Path, fixture: str, layout: str, sources: Sources) -> None:
    from read_conformance import coordinator, fixtures

    from .image import Camera

    vault, order = work / "vault", Order()
    for path, text in OUTSIDE.items() if layout == fixtures.NESTED else ():
        (vault / path).parent.mkdir(parents=True, exist_ok=True)
        (vault / path).write_text(text, encoding="utf-8")
    async with _served(work, vault, None, order, build=True, layout=layout) as door:
        async def quiet() -> None:
            places, store = _places(work, vault)
            await _quiet(Camera(places, store), store, vault, order)

        async def call(tool: str, arguments: dict[str, Any]) -> Any:
            if tool == "manage_memory":
                await quiet()  # the preview of a policy reads page files, and crashes on one that is being replaced
            sources.step(tool)
            return await door.call(tool, arguments)

        await fixtures.build(call, fixture, layout)
        if (made := await call(*plans(layout))).error or "error" in made.reply:
            raise RuntimeError(f"the plan collection was refused: {made.reply!r:.900}")
        print(json.dumps(await door.warm()))
        await quiet()
        store = _places(work, vault)[1]
    if coordinator.publishing(store):
        raise NotQuiet("the build ended while the store published a copy of itself, which no copy of the vault can finish")
    (work / "steps.json").write_text(json.dumps(sources.number), encoding="utf-8")


async def _admit(arguments: argparse.Namespace) -> None:
    """Take a copied vault on under this run's own lease service, and let the product bring its store up to date once.

    The service never saw this store, so the product refuses every save until the owner says that it goes on from
    this copy. `adopt_local_route` is the product's own route for that.
    """
    from read_conformance import coordinator

    from .image import Camera

    work, vault, state_root = Path(arguments.work), Path(arguments.vault), Path(arguments.state_root)
    _set_up(work, state_root, resident=False)
    with coordinator.store_mode(work):
        from evermatter import layout
        from evermatter.collection_store import admission
        from evermatter.governance import principal

        layout.bind(vault)
        with principal.library_scope():
            preview = admission.adopt_local_route(vault)
            admission.adopt_local_route(vault, why="a copy for a comparison", preview_id=preview["preview_id"])
    order = Order()
    async with _served(work, vault, state_root, order, build=False) as door:
        print(json.dumps(await door.warm()))
        places, store = _places(work, vault)
        await _quiet(Camera(places, store), store, vault, order, OPENING_SECONDS)


def _rebuild_reviews(vault: Path) -> None:
    """Bring the projection of the vocabulary reviews up to date, as a reconcile does.

    It names its file by inode number, so in a copied vault the first save drops it, and no later save keeps it up. A
    twin would then never show whether a save maintains it.
    """
    from evermatter.governance import principal
    from evermatter.vocabulary_state import VocabularyState

    with principal.library_scope():
        VocabularyState(vault).rebuild_review_projection()


def _audited(vault: Path, journals: Path) -> dict[str, Any]:
    """The daily audit's own finding on the saves that the core just made (`save_audit`)."""
    from evermatter import save_audit

    report, stop = save_audit.Report(0, 1 << 47), threading.Event()
    with tempfile.TemporaryDirectory(prefix="wc-audit-") as scratch:
        store = save_audit._copy(vault, Path(scratch), stop)
        save_audit._judge(save_audit.Order(
            vault=str(vault), store=str(store), journals=str(journals), since_ms=report.since_ms, until_ms=report.until_ms,
            base_seq=0, base_head=None, pages=save_audit.PAGES, own_pages=save_audit.OWN_PAGES, seconds=CALL_SECONDS,
        ), Path(scratch), report, stop)
    return report.record()


async def _twin(arguments: argparse.Namespace, sources: Sources) -> dict[str, Any]:
    from read_conformance import serve

    from . import between
    from . import candidate as candidates
    from .change_capture import Captured, Watch, kept_copy
    from .image import Camera, Whole

    work = Path(arguments.work)
    vault = Path(arguments.vault or work / "vault")
    state_root = Path(arguments.state_root) if arguments.state_root else None
    chosen: list[Case] = [BY_ID[name] for name in arguments.case]
    if arguments.saves:
        chosen = saves(Path(arguments.saves))
    if arguments.history is not None:
        long = histories.history(arguments.history, arguments.steps)
        chosen = [long.case]
    order, watch = Order(), Watch()
    async with _served(
        work, vault, state_root, order, build=False, watch=watch if arguments.keep else None,
    ) as door:
        print(json.dumps(await door.warm()))
        _rebuild_reviews(vault)
        places, store = _places(work, vault)
        camera = Camera(places, store)
        left_out: list[str] = []
        if arguments.unadvised:
            from .served import advise_as_the_engine

            left_out = advise_as_the_engine()
        candidate: Any = candidates.Python(door, store)
        if arguments.fault:
            candidate = histories.Doctored(candidate, camera, vault, long, arguments.fault)
        elif arguments.doctored:
            from .doctored import Doctored

            candidate = Doctored(candidate, camera, vault, pickle.loads(Path(arguments.reference).read_bytes()))
        core: Any = None
        cores: Sequence[str] = ()  # the commands that the engine saves
        if arguments.served:
            from evermatter import save_route

            from .served import Served

            candidate = core = Served(door, store, vault, pickle.loads(Path(arguments.reference).read_bytes())["steps"])
            core.install()
            cores = save_route.commands()
        if arguments.planned:
            from .planned import Transaction

            core = Transaction()
            core.install(vault)
        await _quiet(camera, store, vault, order, OPENING_SECONDS)
        _look_at_views(vault)
        await _quiet(camera, store, vault, order, OPENING_SECONDS)
        view: Any
        if arguments.keep:
            view = Captured(camera, store, watch, kept_copy(Path(arguments.keep), [vault, state_root or work / "state"]))
        else:
            view = Whole(camera)
        checked = Whole(Camera(places, store)) if arguments.check else None
        steps, missed, unasked, left, ended = [], [], [], None, None
        from evermatter import capture_sweep, save_door
        from evermatter.vault_store import projector

        paused = 0
        capture_sweep._clock = lambda: float(paused * capture_sweep.QUIET_SECONDS)
        save_door.NAMES_SECONDS = OPENING_SECONDS  # a busy machine must not leave names out of a reply that is compared
        projection_of = projector.projection_of

        def without_age(vault_root: Path, rels: list[str]) -> Any:
            """Where the files stand. A wait keeps no age, for SQLite counts it by a clock that nobody holds still."""
            found = projection_of(vault_root, rels)
            return found if found is None or found.age_seconds is None else replace(found, age_seconds=0)

        projector.projection_of = without_age

        async def turn(case: Case, number: int, step: Step, replies: list[Any]) -> bool:
            """Serve one step and record what it stored. False when an earlier reply lacks what it asks for."""
            nonlocal left, paused
            at = candidates.At(case.id, number)
            paused += number % PAUSE_EVERY == 0
            titles_behind, left = await asyncio.to_thread(_titles_at_hand, vault, step.tool not in cores, left)
            view.ready()
            sources.step(f"{case.id}#{number}")
            left_out.clear()
            try:
                sent = _asked(at, step, replies)
            except LookupError as absent:
                if arguments.history is not None:
                    raise  # an earlier save went another way: the history ends here, and what came before is compared
                unasked.append(str(absent))
                return False
            started, titles_moved = time.perf_counter(), False
            async with order.reply_first():
                if step.tool == histories.ANOTHER:
                    await asyncio.to_thread(between.before, vault, step.meanwhile)
                    outcome = serve.Outcome(False, {})
                else:
                    if step.meanwhile and not arguments.served:
                        await asyncio.to_thread(between.before, vault, step.meanwhile)
                        titles_moved, _ = await asyncio.to_thread(_titles_at_hand, vault)
                    outcome = await asyncio.wait_for(candidate.call(at, step, sent), CALL_SECONDS)
            seconds = time.perf_counter() - started
            await _quiet(camera, store, vault, order)
            if candidate.settled(at, view.before):
                await _quiet(camera, store, vault, order)
            if await asyncio.to_thread(_announce_views, store, vault):
                await _quiet(camera, store, vault, order)
            moved = view.look()
            if checked and (full := checked.look()) != moved:
                missed.extend(f"{case.id}#{number}: {tuple(address)}" for address in full.keys() | moved.keys()
                              if full.get(address, "not seen") != moved.get(address, "not seen"))
            replies.append(outcome.reply)
            # A removal leaves no page that could prove it: the audit row that says why the page is gone is asked for anyway.
            removes = isinstance(sent, dict) and sent.get("operation") == "files.delete"
            says, minted = answered(step, outcome.error, outcome.reply), _in_turn(step, _stored_mints(sources.minted(), moved))
            steps.append({
                "at": tuple(at), "tool": step.tool, "expect": step.expect, "says": says, "error": outcome.error,
                "reply": outcome.reply, "claims": says == SAVED and not removes, "changed": moved, "seconds": seconds,
                "minted": sorted({mint.site.split("<")[0] for mint in minted}),
                "mints": [(mint.site, mint.value.hex()) for mint in minted],
                "python_made": candidate.by(at) if arguments.served else None, "titles_behind": titles_behind,
                "titles_moved": titles_moved,
                "advice_left_out": sorted(left_out),
            })
            if arguments.history is not None and says != step.expect:
                # The later steps were drawn for a vault that this step was to make, so one of them would stop on it instead.
                raise RuntimeError(f"it answered {says}, and the steps after it need {step.expect}")
            return True

        for case in chosen:
            replies: list[Any] = []
            for number, step in enumerate(case.steps):
                try:
                    if not await turn(case, number, step, replies):
                        break
                except Exception as error:  # noqa: BLE001 (recorded, and the run is red for it)
                    if arguments.history is None:
                        raise
                    # What the saves before it showed stands, and the saves before it are worth keeping.
                    traceback.print_exc()
                    ended = f"{case.id}#{number} {step.tool}: {type(error).__name__}: {error}"
                    break
        return {
            "columns": camera.columns, "append_only": camera.append_only, "opening": view.opening, "steps": steps,
            "missed": sorted(missed), "unasked": unasked, "ended": ended, "commits": dict(core.made) if core else {}, "timings": getattr(core, "timings", []),
            "audit": _audited(vault, core.core.private / "journal") if arguments.served and not ended else None,
            "proofs": _proofs(store), "threads": sorted({thread.name for thread in threading.enumerate()}),
            "sqlite": sqlite3.sqlite_version,
        }


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="write_conformance child")
    parser.add_argument("--work", required=True)
    parser.add_argument("--build", metavar="FIXTURE")
    parser.add_argument("--layout", help="with --build: where the vault keeps its pages")
    parser.add_argument("--case", action="append", default=[])
    parser.add_argument("--history", type=int, metavar="SEED", help="the history of this seed instead of --case")
    parser.add_argument("--steps", type=int, help="with --history: how many saves of it")
    parser.add_argument("--fault", choices=histories.FAULTS, help="with --history: Python with this fault")
    parser.add_argument("--out")
    parser.add_argument("--admit", action="store_true", help="only let the product take over the copy")
    parser.add_argument("--saves", metavar="JSONL", help="cases from a private file instead of --case")
    parser.add_argument("--vault", help="the vault of a copy, which stands outside --work")
    parser.add_argument("--state-root", help="the state root of that copy")
    parser.add_argument("--keep", help="read only what each step changes; the files as they were are here")
    parser.add_argument("--check", action="store_true", help="with --keep: also read whole images, and name each missed row")
    parser.add_argument("--first", type=int, help="the number of the first step, which sets the clock")
    parser.add_argument("--doctored", action="store_true")
    parser.add_argument("--reference")
    parser.add_argument("--planned", action="store_true", help="commit Python's plans with the core's transaction")
    parser.add_argument("--served", action="store_true", help="have the engine run the commands that it ports")
    parser.add_argument("--unadvised", action="store_true",
                        help="answer with only the part of a save's advice that the engine gives, and name the rest")
    arguments = parser.parse_args(argv)
    work = Path(arguments.work)
    if arguments.build:
        with Sources() as sources:
            asyncio.run(_build(work, arguments.build, arguments.layout, sources))
        return 0
    first = arguments.first or json.loads((work / "steps.json").read_text(encoding="utf-8")) + 1
    if arguments.admit:
        with Sources(first=first):
            asyncio.run(_admit(arguments))
        return 0
    with Sources(first=first) as sources:
        twin = asyncio.run(_twin(arguments, sources))
    Path(arguments.out).write_bytes(pickle.dumps(twin))
    sys.stdout.flush()
    os._exit(0)  # a daemon thread of the product must not hold the twin up, nor write after its last image


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
