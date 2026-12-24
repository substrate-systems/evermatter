"""The arm `engine`: one read engine, asked again what the arm `mix` asked it while `record` listened.

No Python serves beside it, so its cost is a lower bound of what a service in Rust would cost. `OMITTED` says what such a
service would do on top. The number means something only because each reply is compared with the recorded one.

The replayer stays outside the box. It brings the store to the state that each request met, sends the recorded frames,
answers the engine's questions as they were answered then, and changes only what cannot be the same in a restored copy
(`FIELDS`). A frame that the engine gave back in the recording is not sent, except for the steps of a save.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import signal
import sqlite3
import struct
import subprocess
import tempfile
import threading
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from user_cost.record import (
    BLOBS,
    FRAMES,
    PAGE_BYTES,
    RECORDING,
    REQUESTS,
    STATES,
    compact,
    lines,
    now,
    sha256,
    store_pages,
    unfold,
)

#: What the arm `engine` leaves out, for the report to print beside each number of it.
OMITTED: tuple[dict[str, str], ...] = (
    {"part": "listener", "what": "the ingress: HTTP, MCP framing, and the way of each request to a process"},
    {"part": "sign_in", "what": "bearer tokens, sessions, OAuth, and who the caller is"},
    {"part": "access", "what": "the verdict on access: governance, connector ceiling, the digests and the last recheck"},
    {"part": "filter", "what": "the last filter over the whole reply, with the scrubber"},
    {"part": "release", "what": "the search for replaced Sources, and what leads a query of a connected collection"},
    {"part": "receipt", "what": "the disclosure receipt, its lock, and the call ledger"},
    {"part": "frame", "what": "the facts that Python puts into each frame: vocabularies, limits, texts, the owner's day"},
    {"part": "due", "what": "the due items and the other answers to the engine's questions in a recall"},
    {"part": "packing", "what": "the pack of a deep search, the short form of a recall, and the blocks of every reply"},
    {"part": "after_a_read", "what": "the rows that a read leaves: query log, heat, served context, vocabulary claims"},
    {"part": "claim", "what": "the claim of a save under its token, its settlement, the queue of failed saves"},
    {"part": "after_a_save", "what": "the advice, the encoding of a saved page, its derivation by Python, and publishing"},
    {"part": "audit", "what": "the copies of a read that the shadow and the sample compare, and the audit of real saves"},
    {"part": "projection", "what": "writing the saved pages into the files of the vault"},
    {"part": "upkeep", "what": "the file watcher, the upkeep, and the builds of the recall's index and catalogue"},
    {"part": "lease", "what": "the writer lease and its renewal, the grant and the confirmation of a save"},
    {"part": "supervision", "what": "the manager of the processes, their probes and counts, and the link of the two"},
    {"part": "given_back", "what": "each request that the engine gave back, and its work until it did"},
    {"part": "not_ported", "what": "every command that is not ported, among them `create_note` and `edit_note` here"},
)

EPOCH = 1
START_SECONDS = 20.0
#: How long the engine may load what a recall ranks by.
WARM_SECONDS = 180.0
#: How long after a change of the store a request is asked again while the engine loads.
CATCH_UP_SECONDS = 30.0
STOP_SECONDS = 10.0
#: How long a request waits for the earlier ones of its phase that read an earlier store. One of them may never come.
ORDER_SECONDS = 2.0
#: What each step back adds to the schema number of a store file: more than a recorded store ever counts it on.
STEP_BACK = 1 << 16
#: How long a grant holds. Each save gets its own.
GRANT_NS = 120_000_000_000
#: The refusals of a save that are a step of it: the door then sends it once more, with what was missing.
STEP = "unplaced"
NOT_REPLAYED = "saves_not_replayed"

#: The fields of a frame that name what only one run has, and where each stands. `files` has one entry for each file.
FIELDS: dict[str, tuple[str, ...]] = {
    "files": ("store", "files"),
    "gate.lock": ("store", "gate", "lock"),
    "gate.state": ("store", "gate", "state"),
    # The mark lies beside the gate, in the folder of the service that ran.
    "custody_mark": ("state", "read", "store", "custody_mark"),
    # The stamp of the access file holds its inode and its times.
    "access.harmless": ("state", "read", "vault", "access", "harmless"),
    # The engine commits no save whose token is older than an hour.
    "token": ("token",),
}


class Differs(Exception):
    """The replay went another way than the recording. The text names the first place, or the engine's reason."""


def _at(frame: dict[str, Any], path: tuple[str, ...]) -> Any:
    found: Any = frame
    for key in path:
        found = found.get(key) if isinstance(found, dict) else None
    return found


def rewritten(
    frame: dict[str, Any], vault: Path, runtime: Path, token: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """``frame`` for a restored copy, and the names of the fields that got another value."""
    from evermatter import access, read_engine_client, read_gate, runtime_state

    gate = read_gate.frame_paths(vault, runtime) or {}
    anew: dict[str, Callable[[], Any]] = {
        "files": lambda: {name: read_engine_client.file_identity(Path(frame["store"]["root"], name))
                          for name in frame["store"]["files"]},
        "gate.lock": lambda: gate["lock"],
        "gate.state": lambda: gate["state"],
        "custody_mark": lambda: str(runtime_state.vault_file(runtime_state.EMISSION_FILE, vault, runtime)),
        "access.harmless": lambda: list(access.policy_file_stamp(vault)),
        "token": lambda: token,
    }
    old = str(Path(_at(frame, FIELDS["gate.lock"])).parent)
    made, names = copy.deepcopy(frame), []
    for name, path in FIELDS.items():
        if (before := _at(frame, path)) is None:
            continue
        value = anew[name]()
        _at(made, path[:-1])[path[-1]] = value
        if name == "files":
            names += [f"files.{file}" for file in before if before[file] != value[file]]
        elif before != value:
            names.append(name)
    if old != str(Path(gate["lock"]).parent) and (left := next(_naming(made, old), None)):
        raise Differs(f"{left} names the folder of the service that was recorded")
    return made, names


def _naming(value: Any, text: str, path: str = "$") -> Iterator[str]:
    """The paths of the leaves that hold ``text``."""
    if isinstance(value, dict):
        for key, one in value.items():
            yield from _naming(one, text, f"{path}.{key}")
    elif isinstance(value, list):
        for index, one in enumerate(value):
            yield from _naming(one, text, f"{path}[{index}]")
    elif isinstance(value, str) and text in value:
        yield path


def fields_to_rewrite(recording: Path) -> dict[str, int]:
    """How many of the recorded frames that a replay sends hold each field that it has to write anew."""
    found: Counter[str] = Counter()
    for line in lines(recording / FRAMES):
        if line["n"] is None or not _sent_again(line):
            continue
        for name, path in FIELDS.items():
            if (value := _at(line["frame"], path)) is not None:
                found.update([f"files.{file}" for file in value] if name == "files" else [name])
    return dict(sorted(found.items()))


def _is_save(line: dict[str, Any]) -> bool:
    return line["frame"]["op"] == "save"


def _sent_again(line: dict[str, Any]) -> bool:
    """Whether the engine did work here that a replay asks for again: it served, it saved, or it took a step to that."""
    reply = line["reply"] or {}
    return reply.get("status") in ("served", "saved") or _is_save(line) and reply.get("reason") == STEP


def first_difference(one: Any, other: Any, path: str = "$") -> str | None:
    """The first path at which two JSON values differ, the order of keys included. None when they are the same."""
    if type(one) is not type(other):
        return path
    if isinstance(one, dict):
        for key in one:
            if key not in other:
                return f"{path}.{key}"
            if found := first_difference(one[key], other[key], f"{path}.{key}"):
                return found
        if extra := [key for key in other if key not in one]:
            return f"{path}.{extra[0]}"
        return None if list(one) == list(other) else f"{path} (the order of its keys)"
    if isinstance(one, list):
        for index, (left, right) in enumerate(zip(one, other, strict=False)):
            if found := first_difference(left, right, f"{path}[{index}]"):
                return found
        return None if len(one) == len(other) else f"{path}[{min(len(one), len(other))}]"
    return None if one == other else path


def comparable(reply: dict[str, Any], token: str | None = None) -> dict[str, Any]:
    """What two replies to one frame share: all but the id, the timings, and what is declared volatile. ``token`` is the
    one that this reply was asked with, which stands there as `TOKEN`."""
    from evermatter import reply_volatile

    told = json.loads(compact(reply).replace(token, "TOKEN")) if token else reply
    told = {name: value for name, value in told.items() if name not in ("id", "timings")}
    return {**told, **reply_volatile.normalise({"reply": told.get("reply")})}


class ReplayArm:
    """The arm `engine` over one recording. Requests at the same state may be asked from several threads at once."""

    name = "engine"

    def __init__(self, recording: str | os.PathLike[str], engine: str | os.PathLike[str], *,
                 lay_out: Callable[[Path, str, str], Path] | None = None) -> None:
        self.recording, self.engine = Path(recording).absolute(), Path(engine).absolute()
        self.about = json.loads((self.recording / RECORDING).read_text(encoding="utf-8"))
        self.requests = {line["n"]: line for line in lines(self.recording / REQUESTS)}
        self.frames: dict[int | None, list[dict[str, Any]]] = defaultdict(list)
        for line in lines(self.recording / FRAMES):
            self.frames[line["n"]].append(line)
        self.states = _states(self.recording)
        self._lay_out = lay_out
        self._process: subprocess.Popen[bytes] | None = None
        self._client: Any = None
        self._free = threading.Condition()
        self._active = 0
        self._open = True
        #: The state, and the save's own copy of the store on top of it, that the engine reads now.
        self._current: tuple[int, str | None] | None = None
        self._held: dict[str, dict[str, str | None]] = {"store": {}, "vault": {}}
        #: The latest state that the engine can hold something of, and how often the replay went back before it.
        self._latest, self._went_back = (0, False), 0
        #: The requests of each phase that are replayed and did not end yet, and the state that each one reads.
        self._due: dict[str, dict[int, int]] = defaultdict(dict)
        for line in self.requests.values():
            if line["by"] == "rust" or self._is_saved(line["n"]):
                self._due[line["phase"]][line["n"]] = line["state"]
        self._counted = threading.Lock()
        self._rewritten: Counter[str] = Counter()
        self._facts: dict[str, Any] = {"restores": 0, "went_back": 0, "pages_written": 0, "frames_asked_again": 0, "engine_ns": {}}

    # -- the arm -----------------------------------------------------------------------------------------------------

    def start(self, box: Any) -> None:
        """Restore the copy, start the engine on it in ``box``, and return once it holds what a recall reads."""
        from evermatter import read_engine_client, read_engine_supervisor, save_protocol

        lay_out = self._lay_out
        if lay_out is None:
            from user_cost import stores

            lay_out = stores.lay_out
        root = lay_out(Path(self.about["source"]), self.about["mode"], self.about["place"])
        if str(root) != self.about["root"]:
            raise ValueError(f"the copy lies at {root}, and the frames name {self.about['root']}")
        self.vault, self.store = Path(self.about["vault"]), Path(self.about["store"])
        self.runtime = Path(tempfile.mkdtemp(prefix="ur-", dir="/tmp"))  # a socket's path is limited in length
        self.gate(self._open)
        self._restore(0, None)
        self._current = (0, None)
        socket = self.runtime / read_engine_client.SOCKET_NAME
        environment = {name: os.environ[name] for name in read_engine_supervisor._ENGINE_ENVIRONMENT  # noqa: SLF001
                       if name in os.environ}
        self._process = box.popen(
            [str(self.engine), "--socket", str(socket), "--memory-grant-bytes", str(self.about["memory_grant_bytes"]),
             "--watch-stdin"],
            env=environment, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, start_new_session=True)
        until = time.monotonic() + START_SECONDS
        while not socket.exists():
            if self._process.poll() is not None or time.monotonic() > until:
                self.stop()
                raise RuntimeError("the read engine did not start")
            time.sleep(0.01)
        self._client = save_protocol.SaveClient(socket)
        self._client.reopen_store(EPOCH)
        self._warm()

    def processes(self) -> dict[str, int]:
        return {} if self._process is None else {"engine": self._process.pid}

    def ask(self, request: dict[str, Any]) -> dict[str, Any]:
        """Replay one request of the plan. Nothing here raises: what goes wrong is a `failed` with its reason."""
        try:
            return self._answered(request)
        finally:
            if (recorded := self.requests.get(request["n"])) is not None:
                with self._free:
                    self._due[recorded["phase"]].pop(request["n"], None)
                    self._free.notify_all()

    def _is_saved(self, n: int) -> bool:
        return any(_is_save(line) and (line["reply"] or {}).get("status") == "saved" for line in self.frames.get(n, []))

    def _answered(self, request: dict[str, Any]) -> dict[str, Any]:
        recorded, frames = self.requests.get(request["n"]), self.frames.get(request["n"], [])
        if recorded is None:
            return _answer("failed", why="not_recorded")
        is_saved = self._is_saved(request["n"])
        if recorded["by"] != "rust" and not is_saved:
            return _answer("refused", why=recorded["why"] or "served_by_python")
        frames = [line for line in frames if _is_save(line) or _sent_again(line)] if is_saved else frames
        if any(_is_save(line) and not line.get("store") for line in frames):
            return _answer("refused", why=NOT_REPLAYED)
        why = None
        # The store changed under a read that `moved`, so the engine may have read the state before or after it.
        moved = recorded["moved"] and recorded["state"] + 1 < len(self.states)
        for state in (recorded["state"], recorded["state"] + 1) if moved else (recorded["state"],):
            self._in_order(recorded, state)
            try:
                return _answer("ok", by="rust", reply=self._replayed(state, frames))
            except Exception as error:  # noqa: BLE001 - one request that fails must not end the run
                why = why or getattr(error, "reason", None) or str(error) or type(error).__name__
        return _answer("failed", why=why)

    def facts(self) -> dict[str, Any]:
        pid = self.processes().get("engine")
        environment = {} if pid is None else dict(
            one.split("=", 1) for one in Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace").split("\0") if "=" in one)
        told = subprocess.run([self.engine, "--version"], capture_output=True, text=True, check=True).stdout.split()
        with self._counted:
            return {**copy.deepcopy(self._facts), "rewritten": dict(sorted(self._rewritten.items())),
                    "settings": {"engine": environment}, "versions": {"engine": told[-1]},
                    "engine_sha256": sha256(self.engine), "recorded_engine_sha256": self.about["engine_sha256"],
                    "memory_grant_bytes": self.about["memory_grant_bytes"], "omitted": list(OMITTED)}

    def vectors(self) -> dict[str, Any]:
        """The bytes that page vectors take in the engine, and what else it says that it holds."""
        from evermatter import read_engine_client

        try:
            said = read_engine_client.probe(self.runtime / read_engine_client.SOCKET_NAME)
        except read_engine_client.EngineFailure as silent:
            return {"held": None, "why": f"the engine did not answer: {silent}"}
        resident = said.get("resident") or {}
        return {"held": (resident.get("page_vectors") or {}).get("bytes"), "engine": resident}

    def health(self) -> list[str]:
        """What makes a run of this arm worthless. An engine that had to go back loaded what it holds twice, and a real one
        never does."""
        return [f"the store went back {self._went_back} times"] if self._went_back else []

    def stop(self) -> None:
        from evermatter import read_engine_client

        process, self._process = self._process, None
        client, self._client = self._client, None
        if client is not None:
            client.end_grant()
            client.close_store(EPOCH)
        if process is not None:
            process.stdin.close()  # type: ignore[union-attr] - the engine ends with it
            try:
                process.wait(STOP_SECONDS)
            except subprocess.TimeoutExpired:
                process.send_signal(signal.SIGKILL)
                process.wait(read_engine_client.CLOSE_BOUND_SECONDS)
        shutil.rmtree(self.runtime, ignore_errors=True)

    # -- the gate and the store --------------------------------------------------------------------------------------

    def gate(self, is_open: bool, fencing_token: int = 1) -> None:
        """Write the gate as the worker of the recorded store would. The engine takes its lock itself. A gate that is
        closed here stays closed until it is opened here."""
        from evermatter import read_gate, runtime_state

        named = next(line["frame"]["store"] for found in self.frames.values() for line in found if "store" in line["frame"])
        self._open = is_open
        served = (named["store_id"], named["instance_id"], fencing_token) if is_open else None
        read_gate._write(runtime_state.vault_folder(self.runtime, self.vault), read_gate._state(served, EPOCH))  # noqa: SLF001

    def _in_order(self, recorded: dict[str, Any], state: int) -> None:
        """Let the earlier requests that read an earlier store end first. The callers of a burst send at one moment, and the
        one that comes first must not take the store away from another."""
        due = self._due[recorded["phase"]]
        before = lambda: [n for n, reads in due.items() if n < recorded["n"] and reads < state]  # noqa: E731
        with self._free:
            if not self._free.wait_for(lambda: not before(), ORDER_SECONDS):
                for n in before():  # it did not come, so nobody waits for it again
                    del due[n]

    @contextmanager
    def _at_state(self, state: int, copied: str | None) -> Iterator[None]:
        """Hold the store at one state. A change of it waits until no request reads."""
        with self._free:
            while self._active and self._current != (state, copied):
                self._free.wait()
            if self._current != (state, copied):
                self._current = None
                self._restore(state, copied)
                self._current = (state, copied)
            self._active += 1
        try:
            yield
        finally:
            with self._free:
                self._active -= 1
                self._free.notify_all()

    def _restore(self, state: int, copied: str | None) -> None:
        """Bring the files to a state. The store files stay the same files and get only the pages that differ, so the
        engine keeps what it holds of them and reads the change as it reads another process's commit. ``copied`` is a
        save's own copy of the main store.

        The engine follows a file forward only. For an earlier state the files get another schema number, by which it
        loads what it holds anew, and `went_back` counts that."""
        from evermatter.collection_store import connection

        wanted = self.states[state]
        stores = {**wanted["store"], **({connection.STORE_FILENAME: copied} if copied else {})}
        reached = state, bool(copied)  # a save's own copy is later than the state that its request began at
        if reached < self._latest:
            self._went_back += 1
            self._held["store"] = {}
        self._latest = reached
        changed = [name for name in stores if stores[name] != self._held["store"].get(name)]
        gone = [name for name in self._held["store"] if name not in stores]
        pages = {name: wanted["vault"].get(name) for name in {*wanted["vault"], *self._held["vault"]}
                 if wanted["vault"].get(name) != self._held["vault"].get(name)}
        if not changed and not gone and not pages:
            return
        if self._client is not None:
            self._client.end_grant()
            if not self._client.close_store(EPOCH):
                raise Differs("the engine did not close the store")
            if self._process.poll() is not None:
                raise Differs("engine_exit")
        for name in changed:
            self._facts["pages_written"] += put_store(
                self.recording / BLOBS, stores[name], self.store / name, self._went_back)
        for name in gone:
            (self.store / name).unlink(missing_ok=True)
        for name, blob in pages.items():
            page = self.vault / name
            if blob is None:
                page.unlink(missing_ok=True)
                continue
            page.parent.mkdir(parents=True, exist_ok=True)
            fresh = page.with_name(f".{page.name}.replay")
            shutil.copyfile(self.recording / BLOBS / blob, fresh)
            fresh.replace(page)
        self._held = {"store": stores, "vault": dict(wanted["vault"])}
        if self._client is not None:
            self._client.reopen_store(EPOCH)
            self._facts["restores"] += 1
            self._facts["went_back"] = self._went_back

    # -- the frames -------------------------------------------------------------------------------------------------

    def _warm(self) -> None:
        """Ask what the door asks before it opens, until the engine holds its index. These are rehearsals, in no count."""
        rehearsed: dict[str, dict[str, Any]] = {}
        for line in self.frames[None]:
            if line["frame"].get("rehearsal") and line["frame"]["op"] != "save":
                rehearsed[line["frame"]["op"]] = line
        if "recall" not in rehearsed:
            recalls = (line for found in self.frames.values() for line in found if line["frame"]["op"] == "recall")
            if line := next(recalls, None):
                rehearsed["recall"] = {**line, "frame": {**line["frame"], "rehearsal": True}}
        for line in rehearsed.values():
            self._until_warm(line, WARM_SECONDS)

    def _until_warm(self, line: dict[str, Any], seconds: float) -> dict[str, Any]:
        """The engine's reply, once it does not say any more that it loads."""
        until = time.monotonic() + seconds
        while (reply := self._send(line)).get("reason") == "warming" and time.monotonic() < until:
            with self._counted:
                self._facts["frames_asked_again"] += 1
            time.sleep(0.1)
        return reply

    def _replayed(self, state: int, frames: list[dict[str, Any]]) -> Any:
        """The reply of the last frame of a request, once each of them was served at ``state`` as it was then."""
        if not frames:
            raise Differs("no_frame")
        if {tuple(line["part"]) for line in frames} != {(nth, len(frames)) for nth in range(1, len(frames) + 1)}:
            raise Differs("a_frame_is_missing")
        from evermatter import save_protocol

        token, reply = save_protocol.new_token(), None
        for line in frames:
            if not _sent_again(line):
                continue
            copied = next(iter(line["store"].values())) if _is_save(line) else None
            with self._at_state(state, copied):
                if _is_save(line):
                    reply = self._save(line, token)
                else:
                    reply = self._until_warm(line, CATCH_UP_SECONDS)
                self._check(line, reply, token)
        if reply is None:
            raise Differs("no_frame")
        return reply.get("terminal") if reply.get("status") == "saved" else reply.get("reply")

    def _check(self, line: dict[str, Any], reply: dict[str, Any], token: str) -> None:
        then = line["reply"]
        if (reply.get("status"), reply.get("reason")) != (then.get("status"), then.get("reason")):
            raise Differs(str(reply.get("reason") or reply.get("status")))
        is_save = _is_save(line)
        found = first_difference(comparable(then, line["frame"]["token"] if is_save else None),
                                 comparable(reply, token if is_save else None))
        if found:
            raise Differs(f"differs at {found}")
        if reply.get("status") == "saved":
            with self._free:
                # The save changed the store, so whatever comes next restores it.
                self._held["store"], self._current = {}, None
            [(name, kept)] = line["left"].items()
            left = unfold(self.recording / BLOBS, kept, self.runtime / f"left-{token}.sqlite")
            try:
                found = store_difference(left, self.store / name, line["frame"]["token"], token)
            finally:
                left.unlink()
            if found:
                raise Differs(f"the store differs at {found}")

    def _send(self, line: dict[str, Any], token: str | None = None) -> dict[str, Any]:
        """Send one recorded frame, and answer the engine's questions as they were answered then."""
        frame, names = rewritten(line["frame"], self.vault, self.runtime, token)
        told, wrong = iter(line["answers"]), []

        def answer(ask: str, about: Any) -> Any:
            then = next(told, None)
            if then is None or (then["ask"], then["about"]) != (ask, about):
                wrong.append(ask)
                return None
            return then["answer"]

        budget = frame["budget_ms"] + self._client.hard_bound_ms
        until = time.monotonic() + budget / 1000
        connection = self._client._checkout(until)  # noqa: SLF001 - `request` would make a frame of its own
        begun = now()
        try:
            reply = connection.call(frame, until, answer if frame.get("answers") else None)
            if reply.get("op") == "confirm":
                reply = connection.call(self._confirmed(reply, next(told, None)), until)
        except BaseException:
            connection.close()
            raise
        spent = now() - begun
        self._client._checkin(connection)  # noqa: SLF001
        with self._counted:
            if line["n"] is not None:
                self._rewritten.update(names)
                self._facts["engine_ns"][line["n"]] = self._facts["engine_ns"].get(line["n"], 0) + spent
        if wrong:
            raise Differs(f"the engine asked {wrong[0]!r}, which has no recorded answer")
        if reply.get("status") in ("served", "saved") and (unasked := next(told, None)):
            raise Differs(f"the engine did not ask {unasked['ask']!r} as it did then")
        return reply

    # -- saves ------------------------------------------------------------------------------------------------------

    def _confirmed(self, question: dict[str, Any], then: dict[str, Any] | None) -> dict[str, Any]:
        """The recorded confirmation of a save, for the question of this one."""
        from evermatter import save_protocol

        if then is None or then["about"] != question.get("fencing_token"):
            raise Differs("the engine asked to confirm another save")
        said = then["answer"] or {}
        return save_protocol._confirmed(question, (lambda _token: said["governance"]) if said.get("holds") else None)  # noqa: SLF001

    def _save(self, line: dict[str, Any], token: str) -> dict[str, Any]:
        """Give a fresh lease with the terms of the recorded one, and ask for the save under a fresh token."""
        from evermatter import save_protocol

        grants = [one["frame"] for one in self.frames[None] if one["frame"]["op"] == "grant" and one["t"] <= line["t"]]
        if not grants:
            raise Differs("no_grant")
        grant, _names = rewritten(grants[-1], self.vault, self.runtime)
        self.gate(self._open, grant["fencing_token"])
        Path(grant["journal"]).mkdir(mode=0o700, parents=True, exist_ok=True)
        for file in grant["boundary"].values():
            Path(file).parent.mkdir(parents=True, exist_ok=True)
        refused = self._client.grant(
            **{name: grant[name] for name in ("store", "fencing_token", "follows", "coordinated", "sqlite_version")},
            expires_ns=now() + GRANT_NS, journal=Path(grant["journal"]),
            boundary=save_protocol.Boundary(**{name: Path(file) for name, file in grant["boundary"].items()}))
        if refused is not None:
            raise Differs(refused)
        return self._send(line, token)


def put_store(blobs: Path, name: str, target: Path, went_back: int = 0) -> int:
    """Make ``target`` the kept store file ``name``, and return how many pages that took. Nobody has the file open.

    SQLite's own backup would write every page and count the schema number on, and then the engine loads all that it
    holds of the file again. ``went_back`` moves that number on purpose, for an engine that holds a later state.
    """
    if target.exists():
        with closing(sqlite3.connect(target)) as link:
            link.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        if target.with_name(f"{target.name}-wal").exists():  # the last link that closes removes it
            raise Differs(f"{target.name} is still open")
    written = count = 0
    with target.open("r+b" if target.exists() else "w+b") as file:
        for count, page in enumerate(store_pages(blobs, name), 1):
            if count == 1 and went_back:
                number = struct.unpack_from(">I", page, 40)[0] + went_back * STEP_BACK & 0x7FFFFFFF
                page = page[:40] + struct.pack(">I", number) + page[44:]
            if file.read(PAGE_BYTES) != page:
                file.seek((count - 1) * PAGE_BYTES)
                file.write(page)
                file.seek(count * PAGE_BYTES)
                written += 1
        file.truncate(count * PAGE_BYTES)
    return written


def _answer(status: str, *, by: str | None = None, why: str | None = None, reply: Any = None) -> dict[str, Any]:
    return {"status": status, "by": by, "why": why, "reply": reply}


def _states(recording: Path) -> list[dict[str, dict[str, str]]]:
    """Every state whole. A line of the file says only what changed."""
    found: list[dict[str, dict[str, str]]] = []
    for line in lines(recording / STATES):
        before = found[-1] if found else {"store": {}, "vault": {}}
        found.append({part: {name: blob for name, blob in {**before[part], **line[part]}.items() if blob is not None}
                      for part in ("store", "vault")})
    return found


# -- what a save left ---------------------------------------------------------------------------------------------------

#: The values that two runs of one save fill differently because they run at different times, by table and column. What a
#: save draws at random is declared in `stored_rows.DECLARED`, and is taken from there. Nothing else may differ.
RUN_VALUES: dict[tuple[str, str], str] = {
    ("store_pages", "mtime_ns"): "the time of the save",
    ("pages", "mtime_ns"): "the time of the save, as the index has it",
    ("store_audit", "at"): "the time of the save",
    ("store_projection_queue", "queued_at"): "the time of the save",
    ("catalogue_changes", "stamp"): "a trigger draws it with randomblob, as it draws `unit_revisions.revision`",
}


def store_difference(recorded: Path, replayed: Path, then: str, token: str) -> str | None:
    """The first table and column in which two stores differ after one save. ``then`` and ``token`` are the save's token
    in each. None when each table holds the same rows, but for `RUN_VALUES` and what a save draws at random."""
    from evermatter import stored_rows

    drawn = {field: rule for field, rule in stored_rows.DECLARED.items() if rule.moves}
    with closing(sqlite3.connect(f"{replayed.absolute().as_uri()}?mode=ro", uri=True)) as link:
        link.execute("ATTACH ? AS kept", (f"{recorded.absolute().as_uri()}?immutable=1",))
        # A virtual table keeps its rows in ordinary ones, which are read here too.
        tables = {part: {name for name, sql in link.execute(
            f"SELECT name, sql FROM {part}.sqlite_schema WHERE type = 'table'") if not str(sql).startswith("CREATE VIRTUAL")}
            for part in ("main", "kept")}
        if odd := tables["main"] ^ tables["kept"]:
            return f"{min(odd)}: only one store has this table"
        if not tables["main"]:
            return "no table at all"
        for table in sorted(tables["main"]):
            columns, declared = stored_rows.key_columns(link, table)
            keys = [columns.index(name) for name in declared or columns]

            def only(part: str, other: str, mine: str, table: str = table, keys: list[int] = keys) -> dict[Any, tuple[Any, ...]]:
                """The rows that ``part`` alone has, by key, with `TOKEN` for the token of its save."""
                found = link.execute(f'SELECT * FROM {part}."{table}" EXCEPT SELECT * FROM {other}."{table}"')
                rows = [tuple(_without(value, mine) for value in row) for row in found]
                return {tuple(row[at] for at in keys): row for row in rows}

            ours, theirs = only("main", "kept", token), only("kept", "main", then)
            if odd_keys := sorted(ours.keys() ^ theirs.keys(), key=repr):
                holder = "the replay" if odd_keys[0] in ours else "the recording"
                return f"{table}: only {holder} has the row {str(odd_keys[0])[:200]}"
            for key in sorted(ours, key=repr):
                for column, mine, other in zip(columns, ours[key], theirs[key], strict=True):
                    if mine != other and (table, column) not in RUN_VALUES and not stored_rows.normalised(
                            stored_rows.STORE, table, key, column, drawn):
                        return f"{table}.{column} of {str(key)[:200]}"
            counts = [link.execute(f'SELECT count(*) FROM {part}."{table}"').fetchone()[0] for part in ("main", "kept")]
            if counts[0] != counts[1]:
                return f"{table}: {counts[0]} rows, and {counts[1]} in the recording"
    return None


def _without(value: Any, token: str) -> Any:
    if isinstance(value, bytes):
        return value.replace(token.encode(), b"TOKEN")
    return value.replace(token, "TOKEN") if isinstance(value, str) else value
