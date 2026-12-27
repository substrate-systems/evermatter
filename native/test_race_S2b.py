"""Two saves of an uploaded file at the same moment, of which the engine makes at least one.

Each race runs on a real vault behind the service's own door, first with Python alone and then with the engine on. The first
save stands still past its plan and before its commit until the second is there too, so the two overlap each time.

- ``door``: both are public calls. The store thread takes one save at a time (`StoreServer._run` in
  `collection_store/runtime.py` calls ``self._serve(request)`` and looks at its queue again only afterwards), so two calls
  never meet inside the engine. The second waits in that queue, and the tests show what it then gets.
- ``engine``: the second save goes to the engine beside the first, past that queue. The engine has then planned both from
  the same store, and the later one has to be planned anew in its turn (`save/txn.rs`, ``anew``). What the engine refuses
  goes through the door afterwards, as the service does with each refusal.
- ``overtaken``: the same, but the first save is refused in its turn, because its file gets no name. So the second, which
  was planned before that turn, commits before Python makes the first.

One process of its own holds the races of a layout (`python THIS races ...`). ``EVERMATTER_RACE_ROUNDS`` says how often
each race runs.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names:
``PYTHONPATH=src:tests:benchmarks pytest -p conftest native/test_race_S2b.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import contextvars
import dataclasses
import fcntl
import hashlib
import io
import json
import os
import pickle
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

import pytest
from filelock import FileLock
from write_conformance import cli, served

pytestmark = [
    pytest.mark.timeout(1800),
    pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine"),
]

LAYOUTS = ("nested", "root")
PYTHON, DOOR, ENGINE, OVERTAKEN = "python", "door", "engine", "overtaken"
ROUNDS = int(os.environ.get("EVERMATTER_RACE_ROUNDS", "1"))
CHILD_SECONDS = 300 + 30 * ROUNDS
KIND = "app-note"
KEY_META = "io.exomem/idempotency_key"
#: How long the second save has for its plan in the engine, which refuses it with ``deadline`` after that.
PLAN_MS = 120
#: What a busy machine makes the engine say. Such a pair did not overlap, or not as asked, and another pair takes its place.
BUSY = {"deadline", "boundary_busy", "turn_busy", "engine_timeout"}
TRIES = 10


class Race(NamedTuple):
    """One pair of calls: the bytes of each upload, and which upload and which key each of the two calls names."""

    bodies: tuple[bytes, ...]
    uploads: tuple[int, int]
    keys: tuple[int, int]


RACES = {
    "same_bytes": Race((b"buoy,tons\nred,%03d\n",) * 2, (0, 1), (0, 1)),
    "same_upload": Race((b"buoy,tons\ngreen,%03d\n",), (0, 0), (0, 1)),
    "same_key": Race((b"buoy,tons\nwhite,%03d\n",), (0, 0), (0, 0)),
    "same_name": Race((b"buoy,tons\nblack,%03d\n", b"buoy,tons\nbrown,%03d\n"), (0, 1), (0, 1)),
}

#: The races in which the second save can overtake the first. The other two hand over the first save's own upload, which
#: the door holds for one save alone.
RACED = {PYTHON: tuple(RACES), DOOR: tuple(RACES), ENGINE: tuple(RACES), OVERTAKEN: ("same_bytes", "same_name")}


# --- the process that serves the races ---------------------------------------------------------


class _Second:
    """The second save of a pair, put to the engine beside the first one."""

    def __init__(self, root: Path, wire: dict[str, Any], key: str, folder: str, ask: Callable[..., Any], *, resent: bool) -> None:
        self.root, self.wire, self.key, self.folder, self._ask, self.resent = root, wire, key, folder, ask, resent
        self._thread = ThreadPoolExecutor(1)  # one thread, because what holds the upload is bound to its context
        self._held: Any = None
        self._scope: Any = None
        self._places: dict[str, Any] = {}
        self.filed: Any = None
        self.reply: Any = None
        self.token = ""
        #: The latest moment at which the engine can have read this save's frame.
        self.read_by = 0.0

    def hold(self, given: Any) -> None:
        """Hold the upload as the route does for each save. Nothing is stated of one that the first save has claimed."""
        from evermatter import save_route, save_state_files, writer_lease
        from evermatter.governance import principal

        scope = principal.request_scope(principal.effective_principal())

        def enter() -> None:
            # Python answers the engine's question about each page as the caller, who is bound to the context too. The scope is
            # kept, because it ends when nothing holds it any more.
            self._scope = scope
            scope.__enter__()
            # The engine asks for the places of the pages that it finds. With those of the first save's page, which it finds
            # only in its turn, it can make the second save there and then.
            path = f"{self.folder}/{given.day}-{self.wire['title'].replace(' ', '-')}"
            pages = [f"{path}{more}.csv{page}" for more in ("", "-2") for page in ("", ".md")]
            self._places = save_route._state(save_route._route(self.root), "save_source", pages)
            self._held = save_state_files.hold(writer_lease.active_manager(), self.root, self.wire)
            self.filed = self._held.__enter__()

        if self._held is None:
            self._thread.submit(enter).result()

    def send(self, options: dict[str, Any]) -> Any:
        return self._thread.submit(self.ask, options)

    def ask(self, options: dict[str, Any]) -> None:
        """Ask with ids and a token of its own, or with the first save's token for a save that is ``resent``.

        An upload that the first save has claimed is stated to the engine all the same, so that its own checks are seen.
        """
        from evermatter import save_protocol

        file = self.filed.state or options["state"]["file"]
        given = dataclasses.replace(
            options["given"], request_id=str(uuid.uuid4()), idempotency_key=self.key, turn_ns=None,
            ids=[uuid.uuid4().hex for _ in range(save_protocol.IDS)])
        self.token = options["token"] if self.resent else save_protocol.new_token()
        self.reply = self._ask("save_source", self.wire, **{
            **options, "token": self.token, "given": given, "budget_ms": PLAN_MS, "state": {**self._places, "file": file}})
        self.read_by = time.monotonic() - self.reply.timings.get("wall_ms", 0.0) / 1000

    def close(self) -> None:
        """Let the upload go: as kept when the engine saved it, and otherwise back to its caller."""
        from evermatter import save_protocol, write_intake_inputs

        def leave() -> None:
            if self.reply is not None and self.reply.status == save_protocol.SAVED and self.filed.state is not None:
                [row] = self.reply.terminal["leaf_result"]["files"]
                write_intake_inputs.current_source_attempt(self.root).refusals[0] = row  # as `save_state_files._follower`
            self._held.__exit__(None, None, None)
            self._scope.__exit__(None, None, None)

        if self._held is not None:
            self._thread.submit(leave).result()
        self._thread.shutdown()


class _Gate:
    """Holds the first save of a pair still between its plan and its commit until the second one is there."""

    def __init__(self, vault: Path) -> None:
        self.vault, self.core = vault, None
        self.is_armed, self.stands = False, threading.Event()
        #: Whether the first save is still to be asked for its places before it stands still.
        self.places_first = False
        #: Whether the first save is refused in its turn, so that the second one overtakes it.
        self.is_overtaken = False
        #: How many calls waited for the store thread while the first save stood still.
        self.waited = 0
        self.second: _Second | None = None
        #: Whether both saves were planned before one of them could commit.
        self.overlapped = False
        self._asking, self._lock = 0, threading.Lock()
        #: The most saves that the engine had at one time.
        self.at_once = 0

    def arm(self, second: _Second | None, *, places_first: bool) -> None:
        self.stands.clear()
        self.places_first = places_first
        self.waited, self.at_once, self.overlapped, self.second, self.is_armed = 0, 0, False, second, True
        self.is_overtaken = second is not None and not places_first

    def counted(self, ask: Callable[..., Any]) -> Callable[..., Any]:
        def asking(*arguments: Any, **options: Any) -> Any:
            with self._lock:
                self._asking += 1
                self.at_once = max(self.at_once, self._asking)
            try:
                return ask(*arguments, **options)
            finally:
                with self._lock:
                    self._asking -= 1

        return asking

    def _await_call(self) -> None:
        """Wait until the second call waits for the store thread, which runs the first save now."""
        from evermatter.collection_store import runtime

        server, deadline = runtime._SERVERS[self.vault.resolve()], time.monotonic() + 60
        self.stands.set()
        while True:
            with server._condition:
                self.waited = sum(call.client_write for call in server._requests)
            if self.waited:
                return
            if time.monotonic() > deadline:
                raise RuntimeError("the second call never came to the store thread")
            time.sleep(0.001)

    def python(self, commit: Callable[..., Any]) -> Callable[..., Any]:
        """`write.commit`, before which the first save of Python stands still."""
        def waiting(writer: Any, change: Any, *arguments: Any, **options: Any) -> Any:
            if self.core is None and self.is_armed and change.reason == "governed write: capture_source":
                self.is_armed = False
                self._await_call()
            return commit(writer, change, *arguments, **options)

        return waiting

    def engine(self, ask: Callable[..., Any]) -> Callable[..., Any]:
        """`SaveClient.save`, whose first save stands still before the vault's boundary with its plan made."""
        from evermatter import save_place, save_protocol

        def asking(command: str, wire: dict[str, Any], **options: Any) -> Any:
            places, options["places"] = options["places"], None
            if not self.is_armed or command != "save_source":
                return ask(command, wire, **options)
            if self.places_first:
                self.places_first = False
                reply = ask(command, wire, **options)
                self.is_armed = reply.reason == save_protocol.UNPLACED
                return reply
            if self.second is not None:
                self.second.hold(options["given"])
            first = {**options, "places": places, "place": lambda _moves, _until: (save_place.NONE, "conflict")} \
                if self.is_overtaken else options
            reply = self._between(partial(ask, command, wire, **first), options)
            self.is_armed = self.second is None and reply.reason == save_protocol.UNPLACED
            return reply

        return asking

    def _between(self, ask: Callable[[], Any], options: dict[str, Any]) -> Any:
        """`served.Core.between`, with the second save there in place of another writer's commit."""
        engine, second, sent = self.core._process, self.second, None
        with self.core._boundary.lock.open("ab") as held, ThreadPoolExecutor(1) as pool:
            fcntl.flock(held, fcntl.LOCK_EX)
            asked = pool.submit(contextvars.copy_context().run, ask)
            while not asked.done() and not self.core._waits():
                time.sleep(0.0005)
            if asked.done():
                return asked.result()
            if second is not None:
                sent = second.send(options)
                time.sleep(PLAN_MS / 2000)
            # The engine gives up on the boundary after a moment, so its process stands still during the wait.
            stopped = time.monotonic()
            engine.send_signal(signal.SIGSTOP)
            try:
                if sent is None:
                    self._await_call()
                else:
                    time.sleep(1.5 * PLAN_MS / 1000)
                    self.overlapped = self.core._waits() and not asked.done() and not sent.done()
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)
                engine.send_signal(signal.SIGCONT)
            reply = asked.result()
        if second is not None and sent is not None:
            sent.result()
            # The engine had read the second save before it stood still, so the time for that save's plan ended before the
            # first could commit. It is not refused for that, so its plan is one of the store before the first save.
            self.overlapped &= second.read_by < stopped and second.reply.reason not in BUSY and reply.reason not in BUSY
        return reply


class _Races:
    def __init__(self, door: Any, vault: Path, store: Path) -> None:
        self.door, self.vault, self.store = door, vault, store
        self.let_go: list[tuple[str, bool]] = []
        self.gate = _Gate(vault)
        self.ask: Any = None
        self.number = 0

    def install(self) -> None:
        from evermatter import client_artifacts, held_uploads
        from evermatter.vault_store import write

        held_uploads._bindings = lambda: ("an invented caller",)
        release = client_artifacts._release_one

        def let_go(root: Path, artifact: Any, receipt: Any) -> None:
            self.let_go.append((artifact.file_id, receipt is not None))
            release(root, artifact, receipt)

        client_artifacts._release_one = let_go
        write.commit = self.gate.python(write.commit)

    def turn_engine_on(self) -> Path:
        """Put the engine behind the door. Returns the folder of its journals."""
        from evermatter import save_protocol

        class Drawn(dict):
            """Ids of its own for each save, where the comparison of single saves repeats those of Python's twin."""

            def __missing__(self, _at: Any) -> list[str]:
                return [uuid.uuid4().hex for _ in range(24)]

        door, token = served.Served(self.door, self.store, self.vault, []), save_protocol.new_token
        door._ids, door._at = Drawn(), ("a race", 0)  # type: ignore[assignment]
        self.gate.core, client = door.core, door.core.client
        client.hard_bound_ms = 30_000
        client.save = self.ask = self.gate.counted(client.save)
        door.install()
        save_protocol.new_token = token  # the clock of this process runs
        client.save = self.gate.engine(client.save)
        return door.core.private / "journal"

    def upload(self, name: str, content: bytes) -> dict[str, Any]:
        from evermatter import held_uploads

        secret = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
        return held_uploads.hold(self.vault, io.BytesIO(content), lane="source", filename=name, content_type="text/csv",
                                 max_bytes=1 << 20, secret=secret)["file"]

    def is_held(self, file: dict[str, Any]) -> bool:
        from evermatter import held_uploads

        return held_uploads.live(self.vault, file["download_url"]) is not None

    def look(self) -> dict[str, Any]:
        """What the store and the disk hold: the text of each page, and the hash of each file."""
        from evermatter import upload_stage
        from evermatter.collection_store import connection

        with closing(connection.open_reader(self.store, governed=False)) as conn:
            pages = {path: bytes(body).decode() for path, body in conn.execute("SELECT path, body FROM store_pages")}
            files = dict(conn.execute("SELECT path, sha256 FROM store_binaries"))
        [sources] = [Path(path).parent for path in pages if path.endswith("Sources/index.md")]
        disk = {path.relative_to(self.vault).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (self.vault / sources).rglob("*") if path.is_file()}
        # The disk has the pages of the other folders too, of which these saves change the log and the main index.
        above = Path(sources).parent
        for name in ("log.md", "index.md"):
            disk[(above / name).as_posix()] = hashlib.sha256((self.vault / above / name).read_bytes()).hexdigest()
        stage = upload_stage.stage_root(self.vault)
        return {"pages": pages, "files": files, "disk": disk, "sources": sources.as_posix(),
                "stage": sorted(path.name for path in stage.iterdir()) if stage.is_dir() else []}

    async def call(self, wire: dict[str, Any], key: str) -> dict[str, Any]:
        return (await self.door.call("save_source", wire, meta={KEY_META: key})).envelope()

    async def run(self, name: str, mode: str, quiet: Callable[[], Any]) -> dict[str, Any]:
        """One pair of saves, with the store before and after it."""
        self.number += 1
        race, stem = RACES[name], f"{name.replace('_', '-')}-{self.number:03}"
        files = [self.upload(f"{stem}.csv", body % self.number) for body in race.bodies]
        wires = [{"title": stem.replace("-", " "), "source_kind": KIND, "files": [files[at]]} for at in race.uploads]
        keys = [f"{stem}-{key}" for key in race.keys]
        before, made = self.look(), served.made()
        self.let_go.clear()
        second = None
        if mode in (ENGINE, OVERTAKEN):
            second = _Second(self.vault, wires[1], keys[1], f"{before['sources']}/App notes", self.ask, resent=keys[0] == keys[1])
        self.gate.arm(second, places_first=mode == ENGINE)
        first = asyncio.create_task(self.call(wires[0], keys[0]))
        found: dict[str, Any] = {"race": name, "mode": mode, "number": self.number}
        if second is None:
            while not self.gate.stands.is_set() and not first.done():
                await asyncio.sleep(0.001)
            replies = list(await asyncio.gather(first, self.call(wires[1], keys[1])))
        else:
            replies = [await first]
            await asyncio.to_thread(second.close)
            if (beside := second.reply) is not None:
                found["beside"] = (beside.status, beside.reason)
                found["stated"] = second.filed.state is not None
                if beside.status == "unsettled":
                    from evermatter import save_settle

                    settled = await asyncio.to_thread(save_settle.settle, self.vault, second.token)
                    found["settled"] = (settled.saved, settled.result)
            if beside is not None and beside.status == "saved":
                replies.append({"error": False, "reply": beside.terminal["leaf_result"]})
            else:
                replies.append(await self.call(wires[1], keys[1]))
        self.gate.is_armed = False
        await quiet()
        after = self.look()
        return {**found, "overlapped": self.gate.overlapped, "waited": self.gate.waited, "at_once": self.gate.at_once,
                "replies": replies, "made": dict(served.made() - made), "let_go": list(self.let_go),
                "uploads": [(file["file_id"], hashlib.sha256(body % self.number).hexdigest(), self.is_held(file))
                            for file, body in zip(files, race.bodies, strict=True)],
                "before": before, "after": after}


async def _races(arguments: argparse.Namespace) -> dict[str, Any]:
    from write_conformance import child, order
    from write_conformance.image import Camera

    work = Path(arguments.work)
    vault, turns, journals = work / "vault", order.Order(), work / "none"
    child._LOOK_SECONDS = 0.04  # the store is quiet when five looks in a row find it so
    os.environ["EVERMATTER_BUSY_INTAKE_AFTER_SECONDS"] = "600"  # a call that waits gets its answer, and no receipt
    async with child._served(work, vault, None, turns, build=False) as door:
        await door.warm()
        places, store = child._places(work, vault)
        quiet = partial(child._quiet, Camera(places, store), store, vault, turns)
        races = _Races(door, vault, store)
        races.install()
        runs: list[dict[str, Any]] = []
        for mode, names in RACED.items():
            if mode == DOOR:
                journals = races.turn_engine_on()
            await quiet()
            for name in names:
                for _ in range(arguments.rounds):
                    for _ in range(TRIES):
                        runs.append(await races.run(name, mode, quiet))
                        if mode in (PYTHON, DOOR) or runs[-1]["overlapped"]:
                            break
        audit, rebuilt = await asyncio.gather(
            asyncio.to_thread(_whole_audit, vault, journals), asyncio.to_thread(_rebuilt, vault))
        return {"runs": runs, "proofs": child._proofs(store, whole=True), "audit": audit, "rebuilt": rebuilt}


def _whole_audit(vault: Path, journals: Path) -> dict[str, Any]:
    """The daily audit, of every page."""
    from write_conformance import child

    from evermatter import save_audit

    save_audit.PAGES = save_audit.OWN_PAGES = 100_000
    return child._audited(vault, journals)


def _rebuilt(vault: Path) -> dict[str, list[str]]:
    """How the rows of each page differ from those that Python derives again from its text, on a copy of the store."""
    from evermatter import save_audit

    with tempfile.TemporaryDirectory(prefix="race-") as scratch:
        store = save_audit._copy(vault, Path(scratch), threading.Event())
        done = subprocess.run(
            [sys.executable, __file__, "rebuilt", str(vault), str(store)], env={**os.environ, "EVERMATTER_STATE_ROOT": scratch},
            capture_output=True, text=True, timeout=CHILD_SECONDS, check=False)
    if done.returncode:
        raise RuntimeError(done.stderr[-3000:])
    return json.loads(done.stdout.splitlines()[-1])


def _derive_again(vault: Path, store: Path) -> dict[str, list[str]]:
    from evermatter import layout, save_audit_child
    from evermatter.collection_store import connection
    from evermatter.governance.principal import library_scope

    if connection.store_path(vault) != store:
        raise RuntimeError("this process does not hold the copy")
    layout.bind(vault)
    with library_scope(), connection.staging_store(store) as conn:
        again = save_audit_child.Again(conn, vault)
        pages = [path for (path,) in conn.execute("SELECT path FROM store_pages ORDER BY path").fetchall()]
        # A page of the vault from before the races has columns that no row explains; those are no differences.
        return {path: sorted({diff.cls for diff in again.page(path)[0].diffs}) for path in pages}


# --- the runs ---------------------------------------------------------------------------------


def _start(arguments: list[str], log: Path) -> None:
    env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(cli.PACKAGE.parent), *filter(None, [os.environ.get("PYTHONPATH")])])}
    with log.open("w", encoding="utf-8") as stream:
        done = subprocess.run([sys.executable, *arguments], env=env, stdout=stream, stderr=subprocess.STDOUT,
                              timeout=CHILD_SECONDS, check=False)
    assert done.returncode == 0, log.read_text(encoding="utf-8")[-4000:]


def _raced(layout: str, out: Path) -> dict[str, Any]:
    out.mkdir()
    _start(["-m", "write_conformance.child", "--work", str(out / "run"), "--build", "open", "--layout", layout], out / "build.log")
    _start([__file__, "races", "--work", str(out / "run"), "--out", str(out / "found"), "--rounds", str(ROUNDS)], out / "races.log")
    return pickle.loads((out / "found").read_bytes())


@pytest.fixture(scope="session")
def raced(tmp_path_factory: pytest.TempPathFactory, worker_id: str) -> dict[str, dict[str, Any]]:
    """What the races left in each layout. The first test makes them, both layouts at once, for each process of the session."""
    base = tmp_path_factory.getbasetemp()
    shared = (base if worker_id == "master" else base.parent) / "races"
    with FileLock(f"{shared}.lock"):
        if not (shared / "found").exists():
            shared.mkdir()  # fails when the races failed for another process
            with ThreadPoolExecutor(len(LAYOUTS)) as pool:
                found = dict(zip(LAYOUTS, pool.map(lambda layout: _raced(layout, shared / layout), LAYOUTS), strict=True))
            (shared / "found").write_bytes(pickle.dumps(found))
        return pickle.loads((shared / "found").read_bytes())


# --- what one race left -----------------------------------------------------------------------


def _new(run: dict[str, Any], part: str) -> dict[str, str]:
    before, after = run["before"][part], run["after"][part]
    return {path: held for path, held in after.items() if path not in before}


def _files(reply: dict[str, Any]) -> list[dict[str, Any]]:
    assert reply["error"] is False, reply
    return reply["reply"]["files"]


def _count(run: dict[str, Any], when: str, page: str, line: str) -> int:
    """The number that a line of a list says. A kind without a page has no line."""
    counts = re.findall(line, run[when]["pages"][page], re.MULTILINE)
    assert len(counts) == 1 or (when, counts) == ("before", []), (page, line)
    return int(counts[0]) if counts else 0


def _sound(run: dict[str, Any]) -> None:
    """Whether every reply, the store, the disk, the lists and the uploads tell the same story of one race."""
    race, before, after = RACES[run["race"]], run["before"], run["after"]
    pages, files, disk = _new(run, "pages"), _new(run, "files"), _new(run, "disk")
    sources = after["sources"]
    above = sources.removesuffix("Sources")
    shared = {f"{sources}/index.md", f"{above}index.md", f"{above}log.md"}

    # One file and one page for each content, in the store as on the disk, and no other page or file is touched.
    assert sorted(files.values()) == sorted({sha for _, sha, _ in run["uploads"]})
    assert set(pages) == {f"{path}.md" for path in files}
    assert disk == {**files, **{path: hashlib.sha256(text.encode()).hexdigest() for path, text in pages.items()}}
    for path in shared:
        assert after["disk"][path] == hashlib.sha256(after["pages"][path].encode()).hexdigest(), path
    for part in ("pages", "files", "disk"):
        assert {path for path, held in before[part].items() if after[part].get(path) != held} <= shared, part
    for path, sha in files.items():
        assert f"\nevidence_file: {path}\n" in pages[f"{path}.md"] and f"\nbinary_sha256: {sha}\n" in pages[f"{path}.md"]

    # A reply that says saved names a page and a file that are there, with the bytes that its call handed over.
    for reply, at in zip(run["replies"], race.uploads, strict=True):
        [row] = _files(reply)
        assert row["file_id"] == run["uploads"][at][0]
        if row["outcome"] == "stored":
            assert files[row["stored_path"]] == row["hash"] == run["uploads"][at][1]
            assert row["page"] == f"{row['stored_path']}.md"
            identity = row["ref"].rsplit("/", 1)[-1]
            assert f"\nevermatter_id: {identity}\n" in pages[row["page"]]
        else:
            assert "stored_path" not in row or row["stored_path"] is None, row

    # No upload is lost without a save and none is spent twice, and nothing of one is left behind.
    assert [is_held for *_, is_held in run["uploads"]] == [False] * len(race.bodies)
    kept = Counter(file for file, is_kept in run["let_go"] if is_kept)
    assert kept == Counter(file for file, *_ in run["uploads"])
    assert after["stage"] == []

    # Each list has each save once.
    own, main, log = f"{sources}/index.md", f"{above}index.md", f"{above}log.md"
    for path in files:
        short = f"Sources/{path.removeprefix(sources + '/')}"
        assert after["pages"][log].count(f"] add | {short}\n") == 1
        assert after["pages"][main].count(f"`{short}`") == 1
        assert len(re.findall(rf"\[\[(?:[^\]|]*/)?{re.escape(Path(path).name)}[\]|]", after["pages"][own])) == 1
    for page, line in ((own, r"^- App notes .*\((\d+)\)$"), (main, r"^- Sources: (\d+) "), (main, r"^- Sources: .*app notes: (\d+)")):
        assert _count(run, "after", page, line) == _count(run, "before", page, line) + len(files), (page, line)
    held = sum(path.startswith(f"{sources}/App notes/") for path in after["files"])
    assert _count(run, "after", own, r"^- App notes .*\((\d+)\)$") == held


def _plain(run: dict[str, Any], text: str, order: tuple[int, ...] = (0, 1)) -> str:
    """A text without what differs between any two races: the number, the ids, the hashes and the clock."""
    uploads = run["uploads"]
    for at, (file, sha, _) in enumerate(uploads[place] for place in order if place < len(uploads)):
        text = text.replace(file, f"<upload {at}>").replace(sha, f"<bytes {at}>")
    text = re.sub(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", "<id>", text)
    text = re.sub(r"\d{4}-\d\d-\d\d(T[\d:.]+Z)?", "<time>", text)
    return re.sub(rf"({run['race'].replace('_', '[- ]')})[- ]{run['number']:03}", r"\1", text)


def _told(run: dict[str, Any], *, swapped: bool = False) -> dict[str, Any]:
    """The outcome of a race. ``swapped`` tells it with the two calls in the other order."""
    order = (1, 0) if swapped else (0, 1)
    plain = partial(_plain, run, order=order)
    lines = {}
    for path, text in run["after"]["pages"].items():
        added = Counter(text.split("\n"))
        added.subtract(run["before"]["pages"].get(path, "").split("\n"))
        # `_sound` checks the counts, which rise from race to race. The first save of a list opens it with an empty line, and
        # a save after the fiftieth says which old line it dropped.
        told = sorted(plain(line) for line, more in added.items() for _ in range(more)
                      if line and not re.search(r"\(.*\d+\)$|^\(bottom entry drops off at cap-50; ", line))
        if told:
            lines[plain(path)] = told
    rows = [_files(run["replies"][at])[0] for at in order]
    return {
        "files": {plain(path): plain(sha) for path, sha in _new(run, "files").items()},
        "lines": lines,
        "rows": [{name: plain(str(row.get(name))) for name in ("file_id", "outcome", "state", "code", "stored_path", "hash")}
                 for row in rows],
    }


#: Who makes the saves of a race: how many the engine makes, and what Python is asked to make after the engine's refusal.
KNOWN = {"Python: save_source args_unported": 1}  # the engine sends bytes that the vault has to Python
MADE = {"same_bytes": (1, KNOWN), "same_upload": (1, KNOWN), "same_key": (1, {}), "same_name": (2, {})}
#: The same where the second save overtakes the first: Python makes the one whose file got no name.
MADE_OVERTAKEN = (1, {"Python: save_source conflict": 1})


def _makers(run: dict[str, Any]) -> tuple[int, dict[str, int]]:
    made = dict(run["made"])
    return made.pop("core", 0) + (run.get("beside", ("", ""))[0] == "saved"), made


def _of(found: dict[str, Any], mode: str, name: str) -> list[dict[str, Any]]:
    return [run for run in found["runs"] if (run["mode"], run["race"]) == (mode, name)]


# --- the tests --------------------------------------------------------------------------------


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("name", RACES)
def test_two_calls_at_the_same_moment_end_as_they_do_in_python(raced, layout: str, name: str) -> None:
    """Both calls come through the door, and the second is there before the first commits."""
    alone, runs = _of(raced[layout], PYTHON, name), _of(raced[layout], DOOR, name)
    assert len(alone) == len(runs) == ROUNDS
    for run in (*alone, *runs):
        assert run["waited"] == 1, "the two calls did not overlap"
        _sound(run)
        assert _told(run) == _told(alone[0])
        # Each reply is the one of Python, to the last word.
        assert _plain(run, json.dumps(run["replies"])) == _plain(alone[0], json.dumps(alone[0]["replies"]))
    assert [run["made"] for run in alone] == [{}] * ROUNDS
    assert [_makers(run) for run in runs] == [MADE[name]] * ROUNDS


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize(("mode", "name"), [(mode, name) for mode in (ENGINE, OVERTAKEN) for name in RACED[mode]])
def test_two_saves_that_the_engine_has_planned_at_once_end_as_one_of_the_orders_of_python(
    raced, layout: str, mode: str, name: str) -> None:
    alone, runs = _of(raced[layout], PYTHON, name)[0], _of(raced[layout], mode, name)
    overlapped = [run for run in runs if run["overlapped"]]
    assert len(overlapped) == ROUNDS, [(run.get("beside"), run["made"]) for run in runs]
    for run in runs:
        _sound(run)  # that of a pair that did not overlap too
    for run in overlapped:
        assert run["at_once"] == 2
        assert _told(run) == _told(alone, swapped=mode == OVERTAKEN)
        assert _makers(run) == (MADE_OVERTAKEN if mode == OVERTAKEN else MADE[name])


@pytest.mark.parametrize("layout", LAYOUTS)
def test_what_the_engine_says_to_the_save_that_comes_too_late(raced, layout: str) -> None:
    """The engine's own answer, before the door makes anything of it."""
    said = {name: {run["beside"] for run in _of(raced[layout], ENGINE, name) if run["overlapped"]} for name in RACES}
    assert said == {
        "same_bytes": {("refused", "args_unported")},
        "same_upload": {("refused", "args_unported")},
        "same_key": {("unsettled", "token_used")},
        "same_name": {("saved", None)},
    }
    for name, race in RACES.items():
        # The door holds an upload for one save alone, so the second save of the same upload gets nothing to state.
        stated = {run["stated"] for run in _of(raced[layout], ENGINE, name) if run["overlapped"]}
        assert stated == {race.uploads[0] != race.uploads[1]}, name
    for run in _of(raced[layout], ENGINE, "same_key"):
        if run["overlapped"]:
            is_saved, result = run["settled"]
            [row] = _files(run["replies"][0])
            assert is_saved and row["stored_path"] in json.dumps(result, ensure_ascii=False)


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_door_lets_one_save_into_the_engine_at_a_time(raced, layout: str) -> None:
    """`StoreServer._run` in `collection_store/runtime.py`: the store thread serves one request, and the next one stays in
    its queue until ``self._serve(request)`` has returned. So the engine never has two saves of the service at once."""
    runs = [run for name in RACES for run in _of(raced[layout], DOOR, name)]
    assert [(run["waited"], run["at_once"]) for run in runs] == [(1, 1)] * len(RACES) * ROUNDS


@pytest.mark.parametrize("layout", LAYOUTS)
def test_the_store_after_the_races_passes_the_audit_and_the_rebuild(raced, layout: str) -> None:
    found = raced[layout]
    assert found["proofs"]["integrity"] == ["ok"]
    assert found["audit"]["state"] == "checked_pages_equal", found["audit"]
    assert found["audit"]["chain"]["chain"] == "proved"
    saves = sum(found["audit"]["saves"].values())
    runs = found["runs"]
    assert saves == sum(_makers(run)[0] for run in runs), "the audit read another number of saves than the engine made"
    assert saves
    for part in (*found["audit"]["commands"].values(), found["audit"]["python"]):
        assert part["text"]["different"] == 0, found["audit"]
        assert not part["rows"]["classes"], found["audit"]
    assert found["audit"]["examples"] == []
    # Every page that the races made is among those whose rows were derived again.
    assert {path for run in runs for path in _new(run, "pages")} <= set(found["rebuilt"])
    assert {path: classes for path, classes in found["rebuilt"].items() if classes} == {}


if __name__ == "__main__" and sys.argv[1:2] == ["races"]:
    parser = argparse.ArgumentParser()
    parser.add_argument("--work", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--rounds", type=int, required=True)
    said = parser.parse_args(sys.argv[2:])
    Path(said.out).write_bytes(pickle.dumps(asyncio.run(_races(said))))
    sys.stdout.flush()
    os._exit(0)  # no thread of the product may hold the run up
if __name__ == "__main__" and sys.argv[1:2] == ["rebuilt"]:
    print(json.dumps(_derive_again(Path(sys.argv[2]), Path(sys.argv[3]))))
