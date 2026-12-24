"""Record what the arm `mix` asks the read engine, so that `replay` can ask an engine alone the same.

The recorder's own code runs inside the worker and the door of the arm while it records: its memory and its processor
time lie in the box of `mix`. So a run that records is never measured, and stands in the manifest as `recording`.

``python -m user_cost.record --store DIR --plan plan.jsonl --out DIR --engine PATH``

A small module in the release's site-packages wraps `read_engine_client._Connection.call`, which every frame of both
processes passes, except for the greeting of a new connection. Each process writes its own raw file, and `gather` puts
them together in the order in which the frames were sent.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import inspect
import json
import mmap
import os
import shutil
import sqlite3
import struct
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from contextlib import closing
from pathlib import Path
from typing import Any

#: The place of `stores.lay_out` that a recording and its replays share, because the frames hold paths.
PLACE = "engine"
RECORDING, FRAMES, REQUESTS, STATES, BLOBS, MANIFEST = (
    "recording.json", "frames.jsonl", "requests.jsonl", "states.jsonl", "blobs", "manifest.jsonl")
#: The pages of all kept store files, each content once. The blob of a store file lists its pages by their places here.
PAGES, PAGE_BYTES = "pages.bin", 4096
#: The settings of a process that the manifest shows. No name of a credential begins so.
SHOWN = ("EVERMATTER_READ_ENGINE", "EVERMATTER_READ_DOOR_", "EVERMATTER_SAVE_CORE_", "EVERMATTER_DISABLE_",
         "EVERMATTER_ONNX_SHARE_WEIGHTS", "MALLOC_ARENA_MAX")
#: How long the longest wait for a quiet store may be. A store that never rests is recorded as it is then.
RESTLESS_SECONDS = 60.0
#: At most this many saves are recorded with the store as it was right before them.
MOST_SAVES = 20
HOOK_MODULE = "user_cost_recorder"
#: The operations that a request of the plan can lead to. Any other frame belongs to none.
ASKED = ("read", "records", "recall", "search", "save")
#: The kinds of the plan that write nothing.
READS = ("page_read", "records_query", "search", "recall")

HOOK = r'''
"""Writes down each frame that this process sends to the read engine. Planted by user_cost.record."""
import importlib.abc
import importlib.machinery
import json
import os
import sqlite3
import struct
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

FOLDER, MOST_SAVES, ASKED = @SETTINGS@
CLIENT, ROUTE = "evermatter.read_engine_client", "evermatter.save_route"
lock, saves = threading.Lock(), {}
#: For how long the copies of the store have held up the save of this thread.
held = threading.local()


def now():
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def under_way():
    try:
        with open(os.path.join(FOLDER, "under-way")) as file:
            return int(file.read())
    except (OSError, ValueError):
        return None


def role():
    if "evermatter.read_door_process" in sys.orig_argv:
        return "door"
    return "worker" if os.environ.get("EVERMATTER_READ_ENGINE_SOCKET") else "launcher"


def write(line, frame):
    """``frame`` is the text that was sent, and stands in the line as it is."""
    head = json.dumps(line["head"], separators=(",", ":"))[:-1]
    tail = json.dumps(line["tail"], separators=(",", ":"), ensure_ascii=False)[1:]
    text = head.encode() + b',"frame":' + frame + b"," + tail.encode() + b"\n"
    with lock, open(os.path.join(FOLDER, "raw-%d.jsonl" % os.getpid()), "ab") as file:
        file.write(text)


@COPY_STORE@

def keep_store(frame):
    """A copy of the store as it is now, or None after the copies of enough saves. A folder without `.part` is whole."""
    store = frame["store"]["root"]
    with lock:
        folder = os.path.join(FOLDER, "save-" + frame["token"])
        kept = [one for one in os.listdir(FOLDER) if one.startswith("save-")]
        if not os.path.isdir(folder) and len(kept) >= MOST_SAVES:
            return None
        os.makedirs(folder, exist_ok=True)
        name = os.path.join(os.path.basename(folder), str(len(os.listdir(folder))))
        part = os.path.join(FOLDER, name + ".part")
        os.mkdir(part)
    for file in frame["store"]["files"]:
        copy_store(Path(store, file), Path(part, file))
    os.rename(part, os.path.join(FOLDER, name))
    return name


def install(module):
    call, encoded = module._Connection.call, module._encoded

    def recorded(self, frame, deadline, answer=None, *, body=None):
        op = frame.get("op")
        if op == "confirm":
            # The second half of a save: the engine's question was the reply to the first.
            line, sent, copied = saves.pop(id(self), (None, None, 0.0))
            if line is None:
                return call(self, frame, deadline, answer, body=body)
            deadline += copied
            line["tail"]["answers"][-1]["answer"] = {name: frame.get(name) for name in ("holds", "governance")}
            return finish(self, line, sent, lambda: call(self, frame, deadline, answer, body=body))
        sent = encoded(frame) if body is None else body
        belongs, copied = op in ASKED and not frame.get("rehearsal"), 0.0
        head = {"n": under_way() if belongs else None, "t": 0, "process": role(), "pid": os.getpid()}
        tail = {"answers": [], "reply": None, "done": 0}
        if op == "save":
            started = time.monotonic()
            tail["store"] = keep_store(frame)
            copied = time.monotonic() - started
            deadline += copied
            held.seconds = getattr(held, "seconds", 0.0) + copied
        head["t"] = now()
        line = {"head": head, "tail": tail, "frame": frame}

        def noted(ask, about):
            told = {"ask": ask, "about": about, "answer": None}
            tail["answers"].append(told)
            told["answer"] = answer(ask, about)
            return told["answer"]

        return finish(self, line, sent,
                      lambda: call(self, frame, deadline, None if answer is None else noted, body=sent), copied)

    def finish(connection, line, sent, ask, copied=0.0):
        tail = line["tail"]
        try:
            reply = ask()
        except BaseException as error:
            tail["failure"] = str(getattr(error, "reason", None) or type(error).__name__)
            tail["done"] = now()
            write(line, sent)
            raise
        if reply.get("op") == "confirm":
            tail["answers"].append({"ask": "confirm", "about": reply.get("fencing_token"), "answer": None})
            saves[id(connection)] = (line, sent, copied)
            return reply
        tail["reply"], tail["done"] = reply, now()
        if tail.get("store") and reply.get("status") == "saved":
            # Python has not followed the save yet, so this is what the engine alone left.
            tail["left"] = keep_store(line["frame"])
        write(line, sent)
        return reply

    module._Connection.call = recorded


class Clock:
    """`time` without what the copies of the store took. A save asks up to five times within one budget, and each time
    the store is copied first: on the real clock the budget would be gone before the last question."""

    def __getattr__(self, name):
        return getattr(time, name)

    @staticmethod
    def monotonic():
        return time.monotonic() - getattr(held, "seconds", 0.0)


def slow_down(module):
    ask = module._ask

    def asked(*args, **kw):
        held.seconds = 0.0
        try:
            return ask(*args, **kw)
        finally:
            held.seconds = 0.0

    module._ask, module.time = asked, Clock()


CHANGES = {CLIENT: install, ROUTE: slow_down}


class Finder(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path, target=None):
        change = CHANGES.get(name)
        if change is None:
            return None
        spec = importlib.machinery.PathFinder.find_spec(name, path)
        run = spec.loader.exec_module

        def exec_module(module):
            run(module)
            change(module)

        spec.loader.exec_module = exec_module
        return spec


for name, change in CHANGES.items():
    if name in sys.modules:  # another module of the release loaded it first
        change(sys.modules[name])
sys.meta_path.insert(0, Finder())
'''


def plant(site_packages: Path, folder: Path) -> None:
    """Add the recorder's module to a release. Every process of it then writes its frames into ``folder``."""
    settings = repr((str(folder), MOST_SAVES, ASKED))
    source = HOOK.replace("@SETTINGS@", settings).replace("@COPY_STORE@", inspect.getsource(copy_store))
    (site_packages / f"{HOOK_MODULE}.py").write_text(source, encoding="utf-8")
    (site_packages / f"zz_{HOOK_MODULE}.pth").write_text(f"import {HOOK_MODULE}\n", encoding="utf-8")


def lines(path: Path) -> Iterator[Any]:
    """The objects of a `.jsonl` file. Only a newline ends a line: a text may hold every other separator."""
    with path.open("rb") as file:
        for line in file:
            yield json.loads(line)


def sha256(path: Path) -> str:
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def now() -> int:
    return time.clock_gettime_ns(time.CLOCK_BOOTTIME)


def compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def copy_store(source: Path, target: Path) -> None:
    """One state of a SQLite file, its write-ahead log included, as the new file ``target``.

    A backup counts the schema number of its target on. The engine keeps what it holds of a file only under the same
    number, so the copy gets back the number of the source.
    """
    with closing(sqlite3.connect(f"{source.absolute().as_uri()}?mode=ro", uri=True, timeout=30)) as one:
        one.execute("BEGIN")
        schema = one.execute("PRAGMA schema_version").fetchone()[0]  # from here on this link reads one state
        with closing(sqlite3.connect(target)) as other:
            one.backup(other)
    with target.open("r+b") as file:
        file.seek(40)  # where the header of a SQLite file has its schema number
        file.write(struct.pack(">I", schema))


class Blobs:
    """The contents of a recording, each once and under its hash. A store file is kept as the list of its pages."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._places: dict[bytes, int] = {}
        #: The copies of the hook that are folded, by the name that a frame has for them.
        self.folded: dict[str, dict[str, str]] = {}

    def fresh(self) -> Path:
        """The place of a file that is not kept yet."""
        path = self.folder / "fresh"
        path.unlink(missing_ok=True)
        return path

    def keep_store(self, file: Path) -> str:
        """Fold ``file`` into its list and the pages that no file before it had. The file itself goes."""
        if file.stat().st_size % PAGE_BYTES:
            raise ValueError(f"the size of {file} is no multiple of {PAGE_BYTES} bytes")
        whole, places = hashlib.sha256(), []
        with file.open("rb") as source, (self.folder / PAGES).open("ab") as pages:
            end = pages.tell() // PAGE_BYTES
            while page := source.read(PAGE_BYTES):
                whole.update(page)
                place = self._places.setdefault(hashlib.sha256(page).digest(), end)
                if place == end:
                    pages.write(page)
                    end += 1
                places.append(place)
        file.unlink()
        self.fresh().write_bytes(struct.pack(f"<{len(places)}I", *places))
        (self.folder / "fresh").replace(self.folder / whole.hexdigest())
        return whole.hexdigest()

    def fold(self, out: Path) -> None:
        """Fold the copies that the hook made and that are whole. Their empty folders stay, because the hook counts them."""
        for copy in sorted(out.glob("save-*/*")):
            name = copy.relative_to(out).as_posix()
            if copy.suffix != ".part" and name not in self.folded:
                self.folded[name] = {file.name: self.keep_store(file) for file in sorted(copy.iterdir())}


def store_pages(blobs: Path, name: str) -> Iterator[bytes]:
    """The pages of a kept store file, in their order."""
    places = (blobs / name).read_bytes()
    with (blobs / PAGES).open("rb") as file, mmap.mmap(file.fileno(), 0, access=mmap.ACCESS_READ) as pages:
        for (place,) in struct.iter_unpack("<I", places):
            yield pages[place * PAGE_BYTES:(place + 1) * PAGE_BYTES]


def unfold(blobs: Path, name: str, target: Path) -> Path:
    """Put a kept store file together again, byte for byte."""
    whole = hashlib.sha256()
    with target.open("wb") as file:
        for page in store_pages(blobs, name):
            whole.update(page)
            file.write(page)
    if whole.hexdigest() != name:
        raise ValueError(f"the pages of {name} are not those of the file that was kept")
    return target


class States:
    """What the engine could read before each request: the pages of the vault, and the files of the store that a frame
    names. Contents are kept once, under their hash. A line of `states.jsonl` says what changed since the line before.

    Without them a replay would ask about a later store than the one that it restored: Python writes while it records.
    """

    def __init__(self, out: Path, vault: Path, store: Path, quiet: float, blobs: Blobs | None = None) -> None:
        self.vault, self.store, self.quiet = vault, store, quiet
        self.lines, self.blobs = out / STATES, blobs or Blobs(out / BLOBS)
        self.count = 0
        self._held: dict[str, dict[str, Any]] = {"store": {}, "vault": {}}
        self._seen: Any = None

    def look(self, names: frozenset[str]) -> dict[str, dict[str, Any]]:
        """The signature of each file, without its content."""
        def signature(path: Path) -> tuple[int, ...] | None:
            try:
                found = path.lstat()
            except FileNotFoundError:
                return None
            return found.st_ino, found.st_mtime_ns, found.st_size

        pages = {}
        folders = [("", str(self.vault))]
        while folders:
            inside, folder = folders.pop()
            try:
                entries = list(os.scandir(folder))
            except (FileNotFoundError, NotADirectoryError):
                continue  # it went during this walk
            for entry in entries:
                if entry.is_dir(follow_symlinks=False):
                    folders.append((f"{inside}{entry.name}/", entry.path))
                elif entry.is_file(follow_symlinks=False):
                    try:
                        found = entry.stat(follow_symlinks=False)
                    except FileNotFoundError:
                        continue
                    pages[inside + entry.name] = found.st_ino, found.st_mtime_ns, found.st_size
        stores = {name: (signature(self.store / name), signature(self.store / f"{name}-wal")) for name in names}
        return {"store": {name: found for name, found in stores.items() if found[0]}, "vault": pages}

    @staticmethod
    def _decides(looked: dict[str, dict[str, Any]]) -> Any:
        """A read appends its receipt to the vault, and that alone makes no new state."""
        return looked["store"], {path: found for path, found in looked["vault"].items() if "_Governance/events/" not in path}

    def moved(self, names: frozenset[str]) -> bool:
        return self._decides(self.look(names)) != self._seen

    def take(self, names: frozenset[str]) -> int:
        """The number of the state now, once the store has been quiet for a while if it changed."""
        looked = self.look(names)
        if self._decides(looked) == self._seen:
            return self.count - 1
        since, until = time.monotonic(), time.monotonic() + RESTLESS_SECONDS
        while time.monotonic() - since < self.quiet and time.monotonic() < until:
            time.sleep(0.05)
            again = self.look(names)
            if self._decides(again) != self._decides(looked):
                since = time.monotonic()
            looked = again
        changed: dict[str, dict[str, str | None]] = {"store": {}, "vault": {}}
        for part, found in looked.items():
            for name in {*found, *self._held[part]}:
                if name not in found:
                    changed[part][name] = None
                elif self._held[part].get(name) != found[name]:
                    changed[part][name] = self._keep(part, name)
        self._held, self._seen = looked, self._decides(looked)
        with self.lines.open("a", encoding="utf-8") as file:
            file.write(compact({"state": self.count, **changed}) + "\n")
        self.count += 1
        return self.count - 1

    def _keep(self, part: str, name: str) -> str:
        fresh = self.blobs.fresh()
        if part == "store":
            copy_store(self.store / name, fresh)
            return self.blobs.keep_store(fresh)
        shutil.copyfile(self.vault / name, fresh)
        return keep_blob(self.blobs.folder, fresh)


def keep_blob(blobs: Path, file: Path) -> str:
    """Move ``file`` to the name of its hash."""
    name = sha256(file)
    file.replace(blobs / name)
    return name


def raw_lines(out: Path) -> Iterator[tuple[dict[str, Any], str]]:
    """Each line that the processes wrote, and the text of its frame as it was sent."""
    for path in sorted(out.glob("raw-*.jsonl")):
        with path.open("rb") as file:
            for line in file:
                if not line.endswith(b"\n"):
                    continue  # a process that was killed in the middle of a line
                text = line.decode()
                mark = ',"frame":'
                start = text.index(mark) + len(mark)
                _frame, end = json.JSONDecoder().raw_decode(text, start)
                yield json.loads(text), text[start:end]


def names_in(out: Path) -> tuple[Path, frozenset[str]] | None:
    """The store that the frames name so far, and its files. None before the first of them."""
    roots, names = set(), set()
    for line, _sent in raw_lines(out):
        if line["frame"]["op"] in ASKED:
            roots.add(line["frame"]["store"]["root"])
            names.update(line["frame"]["store"]["files"])
    if len(roots) > 1:
        raise ValueError(f"the frames name several stores: {sorted(roots)}")
    return (Path(roots.pop()), frozenset(names)) if roots else None


def gather(out: Path, blobs: Blobs | None = None) -> dict[str, int]:
    """Write `frames.jsonl` from what each process wrote, in the order in which the frames were sent."""
    from evermatter import read_engine_client

    blobs = blobs or Blobs(out / BLOBS)
    blobs.fold(out)
    found = sorted(raw_lines(out), key=lambda one: one[0]["t"])
    of, nth = Counter(line["n"] for line, _sent in found), Counter()
    beside, until = 0, 0
    with (out / FRAMES).open("w", encoding="utf-8", newline="\n") as file:
        for line, sent in found:
            if read_engine_client._encoded(line["frame"]) != sent.encode():  # noqa: SLF001 - the wire's own encoder
                raise ValueError(f"the frame {line['frame'].get('id')} does not come back as it was sent")
            for part in ("store", "left"):
                if line.get(part):
                    line[part] = blobs.folded[line[part]]
            if line["n"] is not None:
                # Which of the request's frames this is, and of how many, so that one that is lost is missed.
                nth[line["n"]] += 1
                line["part"] = [nth[line["n"]], of[line["n"]]]
                # The engine had the frame before this one in hand still. The order here is the one of sending.
                line["beside"] = line["t"] < until
                beside, until = beside + line["beside"], max(until, line["done"])
            head = {name: line.pop(name) for name in ("n", "t", "process", "pid")}
            line.pop("frame")
            file.write(f"{compact(head)[:-1]},\"frame\":{sent},{compact(line)[1:]}\n")
    for left in (*out.glob("raw-*.jsonl"), out / "under-way"):
        left.unlink(missing_ok=True)
    for left in out.glob("save-*"):
        shutil.rmtree(left)
    return {"frames": len(found), "beside": beside}


class Plain:
    """A box that measures nothing and limits nothing."""

    @staticmethod
    def popen(args: Sequence[Any], **kw: Any) -> subprocess.Popen:
        return subprocess.Popen([*map(str, args)], **kw)


def shown_settings(pids: dict[str, int]) -> dict[str, dict[str, str]]:
    """What the running processes have of the settings that make an arm, by role."""
    found = {}
    for role, pid in pids.items():
        pairs = (one.partition("=") for one in Path(f"/proc/{pid}/environ").read_bytes().decode(errors="replace").split("\0"))
        found[role] = {name: value for name, _, value in pairs if name.startswith(SHOWN)}
    return found


def _stamp() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def note(out: Path, line: dict[str, Any]) -> None:
    with (out.parent / MANIFEST).open("a", encoding="utf-8") as file:
        file.write(compact(line) + "\n")


def record(
    make: Callable[[Path, Callable[[Path], None]], Any], store: Path, plan: Path, out: Path, engine: Path, *,
    quiet: float = 1.5, lay_out: Callable[[Path, str, str], Path] | None = None,
) -> dict[str, Any]:
    """Record ``plan``, asked of the arm that ``make(root, hook)`` gives, one request at a time.

    ``quiet`` is how long the store has to rest after a change before the next request. The plan's own pauses are left
    out, and this rest stands for them: without it the next read would meet a store that Python still derives.
    """
    out = Path(out).absolute()
    out.mkdir(parents=True)  # a folder that exists is an error, so no recording is written over
    (out / BLOBS).mkdir()
    if lay_out is None:
        from user_cost import stores

        lay_out = stores.lay_out
    started = {"run": out.name, "arm": "recording", "block": None, "order": None, "again": False, "commit": _commit(),
               "engine_sha256": sha256(engine), "plan_sha256": sha256(plan), "began": _stamp()}
    note(out, {**started, "state": "began"})
    why_not, about, before, after = [], {}, {}, {}
    blobs = Blobs(out / BLOBS)
    try:
        root = lay_out(Path(store), "store", PLACE)
        arm = make(root, lambda site_packages: plant(site_packages, out))
        try:
            arm.start(Plain())
            before = shown_settings(arm.processes())
            about = _ask_all(arm, plan, out, root / "vault", quiet, blobs)
            after = shown_settings(arm.processes())
        finally:
            arm.stop()
        about |= gather(out, blobs) | _facts(out)
        about |= {"form": 1, "commit": started["commit"], "engine_sha256": started["engine_sha256"],
                  "plan_sha256": started["plan_sha256"], "source": str(Path(store).absolute()), "mode": "store",
                  "place": PLACE, "root": str(root), "vault": str(root / "vault")}
        (out / RECORDING).write_text(json.dumps(about, indent=1) + "\n", encoding="utf-8")
    except BaseException as error:
        why_not.append(f"{type(error).__name__}: {error}"[:300])
        raise
    finally:
        files = {path.name: sha256(path) for path in sorted(out.iterdir()) if path.is_file()}
        note(out, {**started, "switches": before, "switches_same_at_end": before == after, "ended": _stamp(),
                   "state": "ended", "valid": not why_not, "why_not": why_not, "files": files})
    return about


def _ask_all(arm: Any, plan: Path, out: Path, vault: Path, quiet: float, blobs: Blobs) -> dict[str, Any]:
    under_way, moved = out / "under-way", 0
    if (named := names_in(out)) is None:
        raise RuntimeError("the arm has asked its engine nothing: the recorder is not in its release, or no door is on")
    store, names = named
    states = States(out, vault, store, quiet, blobs)
    with (out / REQUESTS).open("w", encoding="utf-8") as file:
        for request in lines(plan):
            state = states.take(names)
            under_way.write_text(str(request["n"]))
            begin = now()
            answer = arm.ask(request)
            end = now()
            under_way.write_text("")
            # A read whose store changed under it may have read either state, and its replay may differ for that reason.
            is_moved = request["kind"] in READS and states.moved(names)
            moved += is_moved
            told = compact(answer.get("reply")).encode()
            file.write(compact({
                **{name: request[name] for name in ("n", "phase", "kind")}, "begin": begin, "end": end,
                **{name: answer.get(name) for name in ("status", "by", "why")}, "bytes": len(told),
                "reply": hashlib.sha256(told).hexdigest(), "state": state, "moved": is_moved}) + "\n")
            blobs.fold(out)
    _store, after = names_in(out)
    if after != names:
        raise RuntimeError(f"a frame names files that no state holds: {sorted(after - names)}")
    return {"store": str(store), "states": states.count, "moved": moved}


def _facts(out: Path) -> dict[str, Any]:
    """What a replay needs beside the frames, and which of their fields it will have to write anew."""
    from user_cost import replay

    grants = {found for line in lines(out / FRAMES) if (found := (line["reply"] or {}).get("memory_grant_bytes"))}
    if len(grants) != 1:
        raise RuntimeError(f"the engine of the arm did not say its one memory grant: {sorted(grants)}")
    saves = {line["frame"]["token"] for line in lines(out / FRAMES) if line["frame"]["op"] == "save" and line.get("store")}
    return {"memory_grant_bytes": grants.pop(), "saves_kept": len(saves), "rewritten": replay.fields_to_rewrite(out)}


def _commit() -> str:
    asked = ["git", "-C", str(Path(__file__).parent), "rev-parse", "HEAD"]
    return subprocess.run(asked, capture_output=True, text=True, check=True).stdout.strip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="user_cost.record", description=__doc__.splitlines()[0])
    for name, said in (("store", "the folder of the built vaults"), ("plan", "the requests"),
                       ("out", "the folder of the recording, which must not exist"), ("engine", "the engine's binary")):
        parser.add_argument(f"--{name}", type=Path, required=True, help=said)
    parser.add_argument("--quiet", type=float, default=1.5, help="seconds that the store rests after a change")
    given = parser.parse_args(argv)
    from user_cost import arms

    print(json.dumps(record(lambda root, hook: arms.make("mix", root, engine=given.engine, hook=hook),
                            given.store, given.plan, given.out, given.engine, quiet=given.quiet)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
