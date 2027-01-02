"""The folder listing that the read engine keeps between two requests, against each way in which it could fall behind.

The engine must see every change to the vault's folders that ended before a request began, as a walk of the whole vault
does. ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_L1.py``
"""

from __future__ import annotations

import contextlib
import ctypes
import fcntl
import json
import mmap
import os
import random
import shutil
import signal
import socket
import stat
import struct
import subprocess
import tempfile
import threading
import time
import unicodedata
from collections import Counter
from functools import partial
from pathlib import Path

import pytest
from anyio.from_thread import start_blocking_portal
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import HANG_SECONDS, PATIENT, built_engine, release  # noqa: F401
from test_read_page_parity import (
    INSIGHTS,
    owner_frame,
    python_read,
    queued,
    same_reply,
    save,
    store_vault,
    underived,
)

from evermatter import read_engine_client
from evermatter import server as server_module

pytestmark = [
    pytest.mark.timeout(400),
    pytest.mark.skipif(not os.path.isdir("/proc/self/fdinfo"), reason="the listing is kept on Linux only"),
]

#: The titles of the stored pages. A file outside the store that has one of these names makes the name ambiguous.
NAMES = ("Quay log", "Tide table", "Höhe Mole", "Pier plan", "Moon chart", "Spit walk")
#: What is asked for: each of them by its title, and the second by its file name too.
ASKED = (*NAMES, "stored-1")

#: The job that runs these tests lifts the kernel's limit first, so there a skip would hide them.
needs_namespaces = pytest.mark.skipif(
    not os.environ.get("CI")
    and (shutil.which("unshare") is None or subprocess.run(["unshare", "-Urm", "true"], capture_output=True).returncode != 0),
    reason="this system lets no user make a namespace, so no test can mount",
)


class Engine:
    """One engine process, and what the kernel says that it holds."""

    def __init__(self, binary: Path, folder: Path, root: Path, frame: dict, *, inside: str | None = None):
        folder.mkdir()
        self.root, self.frame, self.socket = root, frame, folder / read_engine_client.SOCKET_NAME
        command = [str(binary), "--socket", str(self.socket), "--watch-stdin"]
        if inside is not None:
            # A user and a mount namespace of its own, where the test may mount and may set a limit.
            command = ["unshare", "-Urm", "sh", "-c", f'{inside}\nexec "$@"', "sh", *command]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE)
        deadline = time.monotonic() + HANG_SECONDS
        while True:
            # The socket has a name a moment before it listens, and the client rests after a first try that fails.
            with contextlib.suppress(read_engine_client.EngineFailure):
                read_engine_client.probe(self.socket)
                break
            assert self.process.poll() is None and time.monotonic() < deadline, "the engine did not start"
            time.sleep(0.005)
        self.client = read_engine_client.ReadEngineClient(self.socket, **PATIENT)
        self.client.reopen_store(1)

    def ask(self, name: str, **frame):
        return self.client.request("read", {"page": name}, **{**self.frame, **frame})

    def taken(self) -> set[str]:
        """The names that a file outside the store has too, as this engine sees the vault now."""
        found = set()
        for name in ASKED:
            reply = self.ask(name)
            if reply.status == "served":
                continue
            assert (reply.status, reply.reason) == ("not_served", "name_unresolved"), (name, reply)
            found.add(name)
        return found

    def watches(self) -> dict[int, int] | None:
        """The inode of each folder that the kernel watches for this engine, with the number of the watch. None when it
        holds no inotify queue."""
        found = None
        for info in Path(f"/proc/{self.process.pid}/fdinfo").iterdir():
            with contextlib.suppress(OSError):
                if "anon_inode:inotify" in os.readlink(f"/proc/{self.process.pid}/fd/{info.name}"):
                    found = found or {}
                    # inotify wd:1 ino:2a sdev:800001 mask:...
                    lines = [line.split() for line in info.read_text().splitlines() if line.startswith("inotify ")]
                    found |= {int(ino.split(":")[1], 16): int(watch.split(":")[1], 16) for _, watch, ino, *_ in lines}
        return found

    def mount(self, *arguments: str | Path) -> None:
        inside = ["nsenter", "-t", str(self.process.pid), "-U", "-m", "--preserve-credentials"]
        subprocess.run([*inside, *map(str, arguments)], check=True)

    def signal(self, number: int) -> None:
        self.process.send_signal(number)
        if number == signal.SIGSTOP:
            while Path(f"/proc/{self.process.pid}/stat").read_text().rsplit(") ", 1)[1][0] != "T":
                time.sleep(0.0005)

    def end(self) -> None:
        self.process.send_signal(signal.SIGCONT)
        self.process.stdin.close()
        try:
            self.process.wait(timeout=HANG_SECONDS)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise


def ballast(root: Path) -> list[Path]:
    """Folders of pictures that keep a first walk busy."""
    folders = [root / "Pictures" / str(at) for at in range(300)]
    for folder in folders:
        folder.mkdir(parents=True)
        for picture in range(40):
            (folder / f"{picture}.png").touch()
    return folders


@contextlib.contextmanager
def halted(engine: Engine, folders: list[Path], **frame):
    """Stop the engine within its first walk, give a folder that it has not read yet and one that it has, and let it go on
    to the end of the request."""
    inodes = {folder.stat().st_ino: folder for folder in folders}

    def ask() -> None:
        # The answer to this request does not matter: the vault changes under it.
        with contextlib.suppress(read_engine_client.EngineFailure):
            engine.ask(NAMES[0], **frame)

    asked = threading.Thread(target=ask)
    asked.start()
    while len(engine.watches() or ()) < 40:
        assert asked.is_alive(), "the walk ended too soon"
    engine.signal(signal.SIGSTOP)
    try:
        watched = engine.watches()
        # The walk may stand in the folder that it took last.
        watched.pop(max(watched, key=watched.get))
        listed = inodes.keys() & watched
        unread = inodes.keys() - engine.watches().keys()
        assert listed and unread, "the engine stopped outside its walk"
        yield inodes[min(unread)], inodes[min(listed)]
    finally:
        engine.signal(signal.SIGCONT)
        asked.join()


class Lock:
    """The key of an encrypted folder (fscrypt), which a user adds and takes away while the vault is in use."""

    def __init__(self, folder: Path):
        self.above = os.open(folder.parent, os.O_RDONLY)
        self.key = self._key(23, 80, struct.pack("II32xII32x", 2, 0, 64, 0) + bytes(range(64)))[8:24]
        inside = os.open(folder, os.O_RDONLY)
        fcntl.ioctl(inside, 0x800C6613, struct.pack("BBBB4x16s", 2, 1, 4, 0, self.key))
        os.close(inside)

    def _key(self, number: int, size: int, argument: bytes) -> bytes:
        changed = bytearray(argument)
        fcntl.ioctl(self.above, 0xC0006600 | size << 16 | number, changed)
        return bytes(changed)

    def open(self) -> None:
        self._key(23, 80, struct.pack("II32xII32x", 2, 0, 64, 0) + bytes(range(64)))

    def close(self) -> None:
        os.sync()
        self._key(24, 64, struct.pack("II32s24x", 2, 0, self.key))


class World:
    """A vault with one stored page for each of `NAMES`, the service in this process, and the engines on the vault."""

    def __init__(self, root: Path, short: Path, binary: Path, portal, client):
        self.root, self.short, self.binary, self.portal, self.client = root, short, binary, portal, client
        self.engines: list[Engine] = []
        self.saves = self.started = 0
        for at in range(len(NAMES)):
            self.save(at)
        self.write("links", "Harbour links", f"See [[{INSIGHTS}/stored-4]] and [[{NAMES[5]}]].")
        self.frame = owner_frame(root)

    def save(self, at: int, body: str = "Plain body.") -> None:
        self.write(f"stored-{at}", NAMES[at], body)

    def write(self, stem: str, title: str, body: str) -> None:
        rel = f"{INSIGHTS}/{stem}.md"
        save(self.root, rel, f"---\ntype: insight\ntitle: {title}\n---\n\n{body}\n")
        deadline = time.monotonic() + 120
        while underived(self.root, rel) or queued(self.root, rel):
            assert time.monotonic() < deadline, "the page and its file did not land"
            time.sleep(0.02)

    def start(self, root: Path | None = None, inside: str | None = None) -> Engine:
        frame = self.frame
        if root is not None:
            # The same store with the vault at another path.
            text = json.dumps(frame["state"]).replace(str(self.root), str(root))
            frame = {**frame, "state": json.loads(text)}
        self.started += 1
        folder = self.short / str(self.started)
        self.engines.append(Engine(self.binary, folder, root or self.root, frame, inside=inside))
        return self.engines[-1]

    def python(self, name: str) -> dict:
        return self.portal.call(python_read, self.client, {"page": name})

    def python_taken(self) -> set[str]:
        """The names that Python finds more than one file for. It reads the files outside the store again after a save."""
        self.saves += 1
        self.save(0, f"Body {self.saves}.")
        found = set()
        for name in NAMES:
            reply = self.python(name)
            if "error" in reply:
                assert reply["error"]["code"] == "AMBIGUOUS_REFERENCE", (name, reply)
                found.add(name)
        return found

    def compare_with_python(self, engine: Engine, tally: Counter, after: str) -> None:
        """Each read by name: the engine gives Python's reply, or refuses where Python finds another file. The links of a
        page: the engine shows them as Python does, or refuses."""
        self.saves += 1
        self.save(0, f"Body {self.saves}.")
        for name in ASKED:
            at = NAMES.index(name) if name in NAMES else 1
            oracle, served = self.python(name), engine.ask(name)
            other = oracle.get("path") != f"{INSIGHTS}/stored-{at}.md"
            tally["python"] += 1
            if served.status == "served":
                assert not other, (name, oracle, after)
                same_reply(oracle, served, name)
                tally["python served"] += 1
            else:
                assert served.reason == "name_unresolved", (name, served, after)
                # The walk may count a file that Python leaves out, such as one with a second hard link.
                tally["python refused"] += other
        served = engine.ask(f"{INSIGHTS}/links.md")
        if served.status == "served":
            args = {"page": f"{INSIGHTS}/links.md"}
            same_reply(self.portal.call(partial(python_read, self.client, args, current=self.root)), served, after)
            tally["links"] += 1
        else:
            assert served.reason in ("page_unported", "name_unresolved"), (served, after)


@pytest.fixture
def world(tmp_path, monkeypatch, coordinator_url, built_engine):  # noqa: F811
    base = tmp_path / "base"
    base.mkdir()
    # The path of a Unix socket is short.
    short = Path(tempfile.mkdtemp(prefix="l1-"))
    with (
        store_vault(base, monkeypatch, coordinator_url) as root,
        start_blocking_portal() as portal,
        portal.wrap_async_context_manager(Client(server_module.build_server(require_auth=False))) as client,
    ):
        world = World(root, short, built_engine, portal, client)
        try:
            yield world
        finally:
            for engine in world.engines:
                engine.end()
            shutil.rmtree(short)


#: Folders of loose files: outside the managed root, and below a dot-named folder in it.
GROUNDS = ("Outside", "Knowledge Base/Notes/.drafts")
#: The names that a writer gives a folder: visible, hidden, skipped by each scan, and in two spellings.
FOLDERS = ("quay", "Quay", "a b", ".kept", ".git", "node_modules", "Höhe", "Ho\u0308he", "x.md", "y" * 200)
AT_FDCWD, AT_EMPTY_PATH, RENAME_NOREPLACE, RENAME_EXCHANGE = -100, 0x1000, 1, 2
LIBC = ctypes.CDLL(None, use_errno=True)


def text_of(name: str) -> str:
    return f"---\ntitle: {name}\n---\n"


def make(place: str) -> None:
    """Make a new file. Unlike `Path.touch` it never opens a pipe that another writer has just put there."""
    os.close(os.open(place, os.O_CREAT | os.O_EXCL))


class Writer:
    """Changes to the loose files of a vault, drawn from a seed, each through another call. One that fails changes nothing."""

    def __init__(self, root: Path, out: Path, seed: int):
        self.grounds, self.out, self.draw = [root / ground for ground in GROUNDS], out, random.Random(seed)
        self.done: list[str] = []
        self.changes = [getattr(self, name) for name in sorted(vars(Writer)) if name.startswith("do_")]

    def folders(self) -> list[str]:
        return [folder for ground in self.grounds for folder, _, _ in os.walk(ground)] or [str(self.grounds[0])]

    def folder(self) -> str:
        """A folder below a ground, or a name for one."""
        below = [folder for folder in self.folders() if Path(folder) not in self.grounds]
        return self.draw.choice(below) if below else self.place()

    def file(self) -> str:
        files = [f"{at}/{name}" for ground in self.grounds for at, _, names in os.walk(ground) for name in names]
        return self.draw.choice(files) if files else self.place()

    def place(self) -> str:
        """A path in some folder, free or taken: most often one that a page has."""
        name = self.draw.choice(NAMES)
        name = self.draw.choice((name, name, name.lower(), unicodedata.normalize("NFD", name)))
        ending = self.draw.choice((".md", ".md", ".md", ".MD", ".txt"))
        name = self.draw.choice((name + ending, name + ending, self.draw.choice(FOLDERS)))
        return f"{self.draw.choice(self.folders())}/{name}"

    def change(self) -> None:
        for ground in self.grounds:
            ground.mkdir(parents=True, exist_ok=True)
        change = self.draw.choice(self.changes)
        if sum(len(names) + len(files) for ground in self.grounds for _, names, files in os.walk(ground)) > 14:
            change = self.draw.choice((self.do_unlink, self.do_remove_tree, self.do_move_out))
        try:
            self.done.append(f"{change.__name__}: {change()}")
        except (OSError, shutil.Error) as error:
            self.done.append(f"{change.__name__}: {type(error).__name__}")

    def rename(self, source: str, target: str, flags: int) -> str:
        if LIBC.renameat2(AT_FDCWD, os.fsencode(source), AT_FDCWD, os.fsencode(target), flags):
            raise OSError(ctypes.get_errno(), "renameat2")
        return f"{source} -> {target}"

    def shell(self, *command: str) -> str:
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False, timeout=HANG_SECONDS)
        return " ".join(command)

    def write(self, path: str) -> None:
        # A pipe with no reader fails so, where a plain open waits for one.
        file = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC | os.O_NONBLOCK)
        os.write(file, text_of(self.draw.choice(NAMES)).encode())
        os.close(file)

    def do_create(self) -> str:
        place = self.place()
        make(place)
        return place

    def do_create_titled(self) -> str:
        place = f"{self.draw.choice(self.folders())}/{self.draw.choice(('one', 'two', 'stored-1'))}.md"
        self.write(place)
        return place

    def do_edit(self) -> str:
        file = self.file()
        self.write(file)
        return file

    def do_save_as_an_editor(self) -> str:
        place = self.place()
        fresh = Path(place + "~")
        fresh.touch()
        os.replace(fresh, place)
        return place

    def do_unlink(self) -> str:
        file = self.file()
        os.unlink(file)
        return file

    def do_unlink_other(self) -> str:
        return self.do_unlink()

    def do_make_folder(self) -> str:
        place = f"{self.draw.choice(self.folders())}/{self.draw.choice(FOLDERS)}"
        os.makedirs(f"{place}/{self.draw.choice(FOLDERS)}")
        make(f"{place}/{self.draw.choice(NAMES)}.md")
        return place

    def do_remove_tree(self) -> str:
        folder = self.folder()
        shutil.rmtree(folder)
        return folder

    def do_move(self) -> str:
        return self.rename(self.file(), self.place(), 0)

    def do_move_folder(self) -> str:
        return self.rename(self.folder(), f"{self.draw.choice(self.folders())}/{self.draw.choice(FOLDERS)}", 0)

    def do_move_without_replacing(self) -> str:
        return self.rename(self.draw.choice((self.file(), self.folder())), self.place(), RENAME_NOREPLACE)

    def do_exchange(self) -> str:
        return self.rename(self.draw.choice((self.file(), self.folder())),
                           self.draw.choice((self.file(), self.folder())), RENAME_EXCHANGE)

    def do_move_out(self) -> str:
        source = self.draw.choice((self.file(), self.folder()))
        return self.rename(source, f"{self.out}/{self.draw.randrange(6)}", 0)

    def do_move_in(self) -> str:
        return self.rename(f"{self.out}/{self.draw.randrange(6)}", self.place(), 0)

    def do_link(self) -> str:
        source, place = self.file(), self.place()
        os.link(source, place, follow_symlinks=False)
        return f"{source} -> {place}"

    def do_link_a_nameless_file(self) -> str:
        place = self.place()
        nameless = os.open(os.path.dirname(place), os.O_TMPFILE | os.O_WRONLY)
        try:
            os.link(f"/proc/self/fd/{nameless}", place, follow_symlinks=True)
        finally:
            os.close(nameless)
        return place

    def do_symlink(self) -> str:
        place = self.place()
        os.symlink(self.draw.choice((self.file(), self.folder(), str(self.out))), place)
        return place

    def do_pipe_or_socket(self) -> str:
        place = self.place()
        if self.draw.random() < 0.5:
            os.mkfifo(place)
        else:
            folder = os.open(os.path.dirname(place), os.O_RDONLY)
            try:
                with socket.socket(socket.AF_UNIX) as made:
                    made.bind(f"/proc/self/fd/{folder}/{os.path.basename(place)}")
            finally:
                os.close(folder)
        return place

    def do_file_to_folder(self) -> str:
        file = self.file()
        os.unlink(file)
        os.mkdir(file)
        make(f"{file}/{self.draw.choice(NAMES)}.md")
        return file

    def do_folder_to_file(self) -> str:
        folder = self.folder()
        shutil.rmtree(folder)
        make(folder)
        return folder

    def do_copy_tree(self) -> str:
        return self.shell("cp", "-a", "--remove-destination", self.folder(), self.place())

    def do_unpack(self) -> str:
        folder, target = self.folder(), self.draw.choice(self.folders())
        if f"{target}/".startswith(f"{folder}/"):
            return "a folder into itself has no end"
        return self.shell("sh", "-c", 'tar -c -C "$1" . | tar -x -C "$2"', "sh", folder, target)

    def do_shell_move(self) -> str:
        return self.shell("mv", "-f", self.draw.choice((self.file(), self.folder())), self.place())

    def do_rights(self) -> str:
        folder = self.folder()
        os.chmod(folder, self.draw.choice((0o000, 0o500, 0o600, 0o700, 0o700)))
        return folder

    def do_no_text(self) -> str:
        place = os.fsencode(self.draw.choice(self.folders())) + b"/z\xff.md"
        if self.draw.random() < 0.5:
            os.mkdir(place)
        else:
            os.close(os.open(place, os.O_CREAT | os.O_EXCL))
        return repr(place)

    def heal(self) -> None:
        """Give each folder its rights back and take away each name that is no text: both end every walk. Pipes go too."""
        for ground in (*self.grounds, self.out):
            ground.chmod(0o700)
            for folder, names, _ in os.walk(os.fsencode(ground)):
                for path in (os.path.join(folder, name) for name in names):
                    if not os.path.islink(path):
                        os.chmod(path, 0o700)
            for folder, names, files in os.walk(os.fsencode(ground), topdown=False):
                for path in (os.path.join(folder, name) for name in names + files):
                    if b"\xff" not in os.path.basename(path) and not stat.S_ISFIFO(os.lstat(path).st_mode):
                        continue
                    shutil.rmtree(path) if os.path.isdir(path) and not os.path.islink(path) else os.unlink(path)


def hunt(world: World, seed: int, seconds: float, rounds: int, tally: Counter, python_every: int = 12) -> None:
    """Change the vault from several threads while an engine answers, and compare it at each quiet point with an engine that
    has just started, which walks, and with Python."""
    out = world.root.parent / f"out-{seed}"
    out.mkdir()
    kept, ends = world.start(), time.monotonic() + seconds
    writers = [Writer(world.root, out, seed * 100 + at) for at in range(4)]
    draw = random.Random(seed)
    try:
        world.compare_with_python(kept, tally, f"seed {seed}, before any change")  # the links are sure to be served here
        for turn in range(rounds):
            if time.monotonic() > ends:
                break
            alone, count = draw.random() < 0.5, draw.choice((1, 1, 2, 5, 25))
            for writer in writers:
                writer.done.clear()
            threads = [
                threading.Thread(target=lambda writer=writer, count=count: [writer.change() for _ in range(count)])
                for writer in (writers[:1] if alone else writers)
            ]
            for thread in threads:
                thread.start()
            while not alone and any(thread.is_alive() for thread in threads):
                # Files move while it reads, so there is no one right answer yet.
                reply = kept.ask(draw.choice(NAMES))
                assert reply.status in ("served", "not_served"), (reply, writers[0].done)
            for thread in threads:
                thread.join()
            for healed in (False, True):
                if healed:
                    writers[0].heal()
                walking = world.start()
                after = f"seed {seed}, turn {turn}, healed {healed}: " + "\n".join(line for w in writers for line in w.done)
                held, read = kept.taken(), walking.taken()
                assert held == read, f"the kept listing, then the walk; {after}"
                tally["compared"] += 1
                tally["some names taken"] += 0 < len(read) < len(ASKED)
                tally["every name refused"] += len(read) == len(ASKED)
                if healed:
                    held, read = kept.watches(), walking.watches()
                    assert held is not None and read is not None, f"an engine gave its listing up for a while; {after}"
                    assert held.keys() == read.keys(), f"a watch is lost or left behind; {after}"
                walking.end()
                world.engines.remove(walking)
            tally["changes"] += sum(len(writer.done) for writer in writers)
            if turn % python_every == python_every - 1:
                world.compare_with_python(kept, tally, after)
    finally:
        # Else nobody can remove the test's folder.
        writers[0].heal()


def test_a_kept_listing_answers_as_python_and_as_a_walk_after_drawn_changes(world):
    """Catches a file that a read by name leaves out, or still counts, after any change that another program made."""
    tally = Counter()
    hunt(world, seed=20261224, seconds=35, rounds=150, tally=tally)
    assert tally["compared"] >= 40 and tally["some names taken"] >= 15 and tally["python"] >= 3 * len(NAMES), tally
    assert tally["python served"] and tally["python refused"] and tally["links"], tally


def point(link: Path, target: Path) -> None:
    """Point a link at another folder in one step, as a release switch or a sync program does."""
    fresh = link.with_name(link.name + "~")
    fresh.symlink_to(target)
    os.replace(fresh, link)


def test_a_root_that_was_another_folder_within_a_walk_is_not_kept(world, tmp_path):
    """Catches a tree with folders of two roots. The link to the vault names another copy for a moment, while the engine
    reads the vault for the first time. Then a page is read by its name as the only one, although a second file has that
    name, until its folder changes again."""
    folders = ballast(world.root)
    copy = tmp_path / "copy"
    shutil.copytree(world.root, copy)
    link = tmp_path / "link"
    link.symlink_to(world.root)
    engine = world.start(link)
    with halted(engine, folders) as (unread, _):
        (unread / f"{NAMES[0]}.md").touch()
        point(link, copy)
    point(link, world.root)
    assert world.start(link).taken() == {NAMES[0]}
    assert engine.taken() == {NAMES[0]}, "the engine goes on with the folders of the other copy"


@needs_namespaces
def test_a_folder_that_was_mounted_over_within_a_walk_is_not_kept(world, tmp_path):
    """Catches a tree that keeps the names of a mounted folder. Another folder is bound over one of the vault's while the
    engine reads the vault for the first time, and is taken away before the next read."""
    folders = ballast(world.root)
    away = tmp_path / "away"
    away.mkdir()
    engine = world.start(inside="true")
    with halted(engine, folders) as (unread, _):
        (unread / f"{NAMES[0]}.md").touch()
        engine.mount("mount", "--bind", away, unread)
    engine.mount("umount", unread)
    assert world.start().taken() == {NAMES[0]}
    assert engine.taken() == {NAMES[0]}, "the engine goes on with the folder that was mounted there"


@needs_namespaces
def test_a_root_that_moves_to_a_second_mount_of_itself_is_looked_at_again(world, tmp_path):
    """Catches an engine that knows the root by its device and inode alone, and so leaves out the files of a drive. The
    vault is bound to a second place, where a drive is mounted in one of its folders, and the link to the vault is then
    pointed at that place."""
    (world.root / "Drive").mkdir()
    link, second = tmp_path / "link", tmp_path / "second"
    link.symlink_to(world.root)
    second.mkdir()
    inside = (f"mount --bind '{world.root}' '{second}' && mount -t tmpfs t '{second}/Drive' && "
              f"touch '{second}/Drive/{NAMES[0]}.md' || exit 1")
    engine = world.start(link, inside)
    assert engine.taken() == set()
    point(link, second)
    assert world.start(link, inside).taken() == {NAMES[0]}
    assert engine.taken() == {NAMES[0]}, "the engine did not see that a drive is mounted below the root now"


@needs_namespaces
def test_a_change_in_the_lower_folder_of_an_overlay_is_seen(world, tmp_path):
    """Catches a listing that is kept on an overlay: another program can go on writing the folder below it, and a file that
    comes there is in the vault at once."""
    (world.root / "Outside").mkdir()
    over, empty = tmp_path / "over", tmp_path / "empty"
    over.mkdir()
    empty.mkdir()
    inside = f"mount -t overlay o -o 'lowerdir={world.root}:{empty}' '{over}' || exit 1"
    engine = world.start(over, inside)
    assert engine.taken() == set()
    (world.root / "Outside" / f"{NAMES[0]}.md").touch()
    assert world.start(over, inside).taken() == {NAMES[0]}
    assert engine.taken() == {NAMES[0]}, "an overlay gives no event for a change below it"


@pytest.fixture
def encrypted(world):
    """An encrypted folder of the vault and its key. It needs a temporary folder on ext4 with the feature `encrypt`:
    ``mkfs.ext4 -O encrypt``, a loop mount and ``--basetemp``."""
    folder = world.root / "Private"
    folder.mkdir()
    try:
        return folder, Lock(folder)
    except OSError as error:
        pytest.skip(f"the temporary folder's file system encrypts no folder: {error}")


def test_a_folder_that_is_unlocked_is_read_again(world, encrypted):
    """Catches a listing that is kept over an encrypted folder: when a person unlocks it, its files are there at once."""
    folder, lock = encrypted
    (folder / f"{NAMES[0]}.md").touch()
    lock.close()
    assert os.listdir(folder) != [f"{NAMES[0]}.md"], "the folder is not locked"
    engine = world.start()
    assert engine.taken() == set()
    lock.open()
    assert world.start().taken() == {NAMES[0]}
    assert engine.taken() == {NAMES[0]}, "the new names of an unlocked folder come without an event"


def test_a_kept_folder_can_still_be_locked(world, encrypted):
    """Catches an engine that watches an encrypted folder. The watch holds the folder in the kernel's memory, so once a
    person locks it, anybody who may list it would still read the names of its files."""
    folder, lock = encrypted
    (folder / "harbour plan.md").touch()
    world.start().taken()
    lock.close()
    assert os.listdir(folder) != ["harbour plan.md"], "the names in a locked folder can still be read"


def test_a_title_that_is_written_through_a_mapping_is_read_again_once_the_files_time_moves(world):
    """Catches a title that stays old for good, and states a limit that the design accepts. A program keeps a loose file
    mapped and writes its title a second time, some seconds after the first. The kernel moves the file's times only at the
    first write, so the engine may answer with the old title, where Python reads the new one, until they move again."""
    file = world.root / "Outside" / "note.md"
    file.parent.mkdir()
    file.write_text(text_of("Quay lug"), encoding="utf-8")
    engine = world.start()
    with file.open("r+b") as opened, mmap.mmap(opened.fileno(), 0) as mapped:
        at = mapped.find(b"lug")
        mapped[at : at + 3] = b"lag"
        time.sleep(3.2)
        assert engine.taken() == set()
        mapped[at : at + 3] = b"log"
        assert world.python_taken() == {NAMES[0]}
    os.utime(file)
    assert engine.taken() == {NAMES[0]}


def test_a_file_that_becomes_a_pipe_within_a_read_does_not_hang_the_engine(world):
    """Catches a read that opens whatever stands at a listed path. A program puts a named pipe in the place of a loose file
    while the engine walks: an engine that waits for a writer of the pipe never replies, and loses the thread for good."""
    folders = ballast(world.root)
    for folder in folders:
        (folder / "note.md").touch()
    engine = world.start()
    with halted(engine, folders, budget_ms=8_000, wait_ms=8_000) as (_, listed):
        (listed / "note.md").unlink()
        os.mkfifo(listed / "note.md")
    waiting = b"wait_for_partner"
    threads = Path(f"/proc/{engine.process.pid}/task").iterdir()
    assert waiting not in [(thread / "wchan").read_bytes() for thread in threads], "a thread waits on the pipe for ever"


def loose(world: World, at: int) -> Path:
    """A loose file with the name of a stored page."""
    file = world.root / "Outside" / f"{NAMES[at]}.md"
    file.parent.mkdir(exist_ok=True)
    file.touch()
    return file


@needs_namespaces
def test_nothing_is_kept_while_a_folder_of_the_vault_is_mounted(world, tmp_path):
    """Catches an engine that keeps its listing when a drive comes into the vault, or that begins one above a drive, and
    so reads a page as the only one with its name although the drive holds another."""
    drive = world.root / "Drive"
    drive.mkdir()
    engine = world.start(inside="true")
    assert (engine.taken(), drive.stat().st_ino in engine.watches()) == (set(), True)
    away = tmp_path / "away"
    away.mkdir()
    (away / f"{NAMES[0]}.md").touch()
    engine.mount("mount", "--bind", away, drive)
    assert (engine.taken(), engine.watches()) == ({NAMES[0]}, None)
    (away / f"{NAMES[1]}.md").touch()
    assert engine.taken() == set(NAMES[:2])
    engine.mount("umount", drive)
    assert engine.taken() == set()

    late = world.start(inside=f"mount --bind '{away}' '{drive}' || exit 1")
    assert (late.taken(), late.watches()) == (set(NAMES[:2]), None)


@needs_namespaces
def test_a_mount_elsewhere_costs_no_walk(world, tmp_path):
    """Catches an engine that lists the whole vault again whenever a container starts or stops on the machine."""
    elsewhere, gone = tmp_path / "elsewhere", world.root / "Gone"
    elsewhere.mkdir()
    gone.mkdir()
    engine = world.start(inside="true")
    assert engine.taken() == set()
    loose(world, 0)
    assert engine.taken() == {NAMES[0]}
    gone.rmdir()
    assert engine.taken() == {NAMES[0]}
    # The kernel numbers the watches of one listing from 1 and uses no number twice. So this listing has a gap for the
    # folder that is gone, and a new one would have none.
    before = engine.watches()
    assert max(before.values()) > len(before)
    for command in (("mount", "-t", "tmpfs", "t", elsewhere), ("umount", elsewhere)):
        engine.mount(*command)
        assert (engine.taken(), engine.watches()) == ({NAMES[0]}, before), command
    loose(world, 1)
    assert (engine.taken(), engine.watches()) == (set(NAMES[:2]), before)


@needs_namespaces
@pytest.mark.parametrize("inside", [
    pytest.param("echo 12 > /proc/sys/user/max_inotify_watches || exit 1", id="the kernel gives no more watches"),
    pytest.param("echo 0 > /proc/sys/user/max_inotify_instances || exit 1", id="the kernel gives no queue"),
    pytest.param("mount -t tmpfs t /proc || exit 1", id="no proc"),
])
def test_an_engine_that_may_not_watch_walks_and_holds_nothing(world, inside):
    """Catches a refusal of the kernel that ends a read or that leaves a part of the vault out, now or at the next reads,
    and watches that the engine holds although they do not serve it."""
    engine = world.start(inside=inside)
    file = loose(world, 0)
    assert (engine.taken(), engine.watches()) == ({NAMES[0]}, None)
    file.unlink()
    loose(world, 1)
    assert (engine.taken(), engine.watches()) == ({NAMES[1]}, None)


@needs_namespaces
def test_an_engine_leaves_half_of_the_watches_to_other_programs(world, tmp_path):
    """Catches an engine that takes the watches which the user's editor and the service need."""
    folders = len(world.start().taken() or world.engines[-1].watches())
    for limit, kept in ((2 * folders, folders), (2 * folders - 2, None)):
        said = tmp_path / f"limit-{limit}"
        said.write_text(f"{limit}\n")
        engine = world.start(inside=f"mount --bind '{said}' /proc/sys/fs/inotify/max_user_watches || exit 1")
        assert engine.taken() == set()
        assert (engine.watches() and len(engine.watches())) == kept, f"{folders} folders, {limit} watches"


@needs_namespaces
def test_nothing_is_kept_on_a_file_system_that_is_not_listed(world, tmp_path):
    """Catches a listing that is kept where another computer, or a program, can change files without an event."""
    other = tmp_path / "other"
    other.mkdir()
    engine = world.start(other, f"mount -t ramfs r '{other}' && cp -a '{world.root}/.' '{other}' || exit 1")
    assert (engine.taken(), engine.watches()) == (set(), None)
    engine.mount("mkdir", other / "Outside")
    engine.mount("touch", other / "Outside" / f"{NAMES[0]}.md")
    assert (engine.taken(), engine.watches()) == ({NAMES[0]}, None)


def test_a_root_that_may_no_longer_be_read_is_not_answered_from_memory(world):
    """Catches an engine that passes over an event of the root itself, and tells from memory what the disk refuses now."""
    engine = world.start()
    assert engine.taken() == set()
    rights = world.root.stat().st_mode
    world.root.chmod(0o300)
    try:
        if os.access(world.root, os.R_OK):
            pytest.skip("this user reads every folder")
        assert world.start().taken() == set(ASKED), "a walk reads the root"
        assert engine.taken() == set(ASKED)
    finally:
        world.root.chmod(rights)
    assert engine.taken() == set()


def test_a_drive_that_was_away_is_read_again(world, tmp_path):
    """Catches an engine that passes over the end of its watches. A vault lies on a drive that is taken out, changed on
    another computer and put back: its root has the same device and the same inode as before. Only root can mount one."""
    image, drive = tmp_path / "drive.img", tmp_path / "drive"
    drive.mkdir()

    def run(*command) -> None:
        subprocess.run(list(map(str, command)), check=True, capture_output=True)

    def put_in() -> None:
        run("mount", loop, drive)

    if os.geteuid() != 0 or shutil.which("mkfs.ext4") is None:
        pytest.skip("only root mounts a drive")
    with image.open("wb") as made:
        made.truncate(64 << 20)
    run("mkfs.ext4", "-q", image)
    loop = subprocess.run(["losetup", "-f", "--show", image], check=True, capture_output=True, text=True).stdout.strip()
    try:
        put_in()
        try:
            shutil.copytree(world.root, drive, symlinks=True, dirs_exist_ok=True)
            (drive / "Outside").mkdir()
            engine = world.start(drive)
            place = drive.stat()
            assert engine.taken() == set() and engine.watches()
            run("umount", drive)
            put_in()
            # Another computer made this change, so no event of this engine tells of it.
            (drive / "Outside" / f"{NAMES[0]}.md").touch()
            assert (drive.stat().st_dev, drive.stat().st_ino) == (place.st_dev, place.st_ino)
            assert engine.taken() == {NAMES[0]}
        finally:
            run("umount", drive)
    finally:
        run("losetup", "-d", loop)


def test_a_link_to_the_vault_that_names_another_folder_is_followed(world, tmp_path):
    """Catches an engine that goes on with the folders of the vault which the link to it named before."""
    copy, link = tmp_path / "copy", tmp_path / "link"
    shutil.copytree(world.root, copy)
    loose(world, 0)
    link.symlink_to(copy)
    engine = world.start(link)
    for target, taken in ((world.root, {NAMES[0]}), (copy, set())):
        assert engine.taken() != taken
        point(link, target)
        assert engine.taken() == taken


def test_a_title_that_is_written_again_at_once_is_read_again(world):
    """Catches a title that the engine takes for settled when the file was written a moment ago."""
    file = world.root / "Outside" / "note.md"
    file.parent.mkdir()
    file.write_text(text_of("Quay lug"), encoding="utf-8")
    engine = world.start()
    with file.open("r+b") as opened, mmap.mmap(opened.fileno(), 0) as mapped:
        at = mapped.find(b"lug")
        for name, taken in ((b"lag", set()), (b"log", {NAMES[0]}), (b"lag", set())):
            mapped[at : at + 3] = name
            assert engine.taken() == taken
