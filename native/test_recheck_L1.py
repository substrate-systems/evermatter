"""The folder listing that the read engine keeps between two requests, against mounts that come and go.

A mount gives no event, so the engine has to find it in the kernel's table, by the open root, or when it opens a folder.
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_recheck_L1.py``
"""

from __future__ import annotations

import json
import os
import platform
import random
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_read_engine import built_engine  # noqa: F401
from test_review_L1 import (  # noqa: F401
    ASKED,
    NAMES,
    Engine,
    World,
    loose,
    needs_namespaces,
    point,
    world,
)

from evermatter import read_door_serve, read_engine_client

pytestmark = [
    pytest.mark.timeout(400),
    pytest.mark.skipif(not os.path.isdir("/proc/self/fdinfo"), reason="the listing is kept on Linux only"),
]

#: Runs inside the namespace: one call of the kernel for each line that it reads, and its error for an answer.
INSIDE = r"""
import ctypes, json, os, sys
libc = ctypes.CDLL(None, use_errno=True)
def call(function, *arguments):
    arguments = [os.fsencode(at) if isinstance(at, str) else at for at in arguments]
    return ctypes.get_errno() if function(*arguments) else 0
def mount(source, target, kind, flags):
    return call(libc.mount, source, target, kind, ctypes.c_ulong(flags), None)
def umount(target, flags):
    return call(libc.umount2, target, flags)
def rename(source, target):
    return call(libc.rename, source, target)
def exchange(source, target):
    return call(libc.renameat2, -100, source, -100, target, 2)
def touch(path):
    os.close(os.open(path, os.O_CREAT | os.O_EXCL))
def names(root):
    found = []
    def fail(error):
        raise error
    for at, below, files in os.walk(root, onerror=fail):
        below[:] = [name for name in below if name not in (".git", "node_modules")]
        found += [os.path.relpath(os.path.join(at, name), root) for name in files]
    return found
def places(below):
    table = open("/proc/self/mountinfo", "rb").read().decode("utf-8", "surrogateescape").splitlines()
    found = [line.split(" ")[4].encode("latin-1", "backslashreplace").decode("unicode_escape") for line in table]
    return [place for place in found if place.startswith(below + "/")]
for line in sys.stdin:
    name, *arguments = json.loads(line)
    try:
        answer = (globals().get(name) or getattr(os, name))(*arguments)
    except OSError as error:
        answer = error.errno
    print(json.dumps(answer), flush=True)
"""
#: The number of `inotify_add_watch`.
WATCH = {"x86_64": 254, "aarch64": 27}
BIND, MOVE, REC, SHARED, PRIVATE, LAZY = 4096, 8192, 16384, 1 << 20, 1 << 18, 2


class Space:
    """A user and a mount namespace of its own, for a mounting program and for each engine that starts after it."""

    def __init__(self, world: World, folder: Path):  # noqa: F811
        self.binary = world.binary
        self.held = subprocess.Popen(["unshare", "-Urm", sys.executable, "-c", INSIDE], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True)
        folder.mkdir()
        self.run("getpid")
        into = folder / "engine.sh"
        into.write_text(f'#!/bin/sh\nexec nsenter -t {self.held.pid} -U -m --preserve-credentials "{world.binary}" "$@"\n')
        into.chmod(0o755)
        world.binary = into

    def run(self, *command):
        """What the call gives: None or 0, or the number of its error."""
        self.held.stdin.write(json.dumps([str(at) if isinstance(at, Path) else at for at in command]) + "\n")
        self.held.stdin.flush()
        return json.loads(self.held.stdout.readline())

    def end(self) -> None:
        self.held.stdin.close()
        self.held.wait()


@pytest.fixture
def space(world, tmp_path):  # noqa: F811
    space = Space(world, tmp_path / "space")
    yield space
    space.end()


class Mounter:
    """Mounts and renames around a vault, drawn from a seed. The vault is `above/vault`, reached by a link.

    A change is made within the engine's namespace, where it meets what is mounted, or outside of it, where it changes the
    folders below the mounts."""

    def __init__(self, space: Space, above: Path, link: Path, seed: int):
        self.space, self.above, self.link, self.draw = space, above, link, random.Random(seed)
        self.root, self.away = above / "vault", above.parent / "away"
        self.twin = above.parent / "twin" / "vault"
        self.second, self.other = above.parent / "second", above.parent / "other"
        for place in (self.away, self.second, self.other):
            place.mkdir(exist_ok=True)
        self.grounds = [self.root / "Outside", self.root / "Knowledge Base" / "Notes" / ".talk.parts", self.twin / "Outside"]
        for ground in (*self.grounds, self.away):
            for name in ("quay", "quay/inner", "tide log", ".git", ".git/hold"):
                (ground / name).mkdir(parents=True, exist_ok=True)
        self.mounted: list[Path] = []
        self.done: list[str] = []
        self.count: Counter = Counter()
        self.changes = [getattr(self, name) for name in sorted(vars(Mounter)) if name.startswith("do_")]

    def folder(self) -> Path:
        """A folder in the vault or in the folder beside it, as it is below the mounts."""
        ground = self.draw.choice((*self.grounds, *self.grounds[:2], self.away))
        found = [Path(at) for at, _, _ in os.walk(ground)]
        return self.draw.choice(found) if found else ground

    def target(self) -> Path:
        """What a mount may cover: most often a folder in the vault, else its root, one above it, or one elsewhere."""
        if self.draw.random() < 0.75:
            return self.folder()
        return self.draw.choice((self.root, self.root, self.above, self.second, self.second / "Outside", self.other))

    def source(self) -> Path:
        return self.draw.choice((self.folder(), self.folder(), self.away, self.root, self.other))

    def page(self, folder: Path) -> Path:
        return folder / f"{self.draw.choice(NAMES)}.md"

    def change(self) -> None:
        change = self.draw.choice(self.changes)
        try:
            answer = change()
        except (OSError, shutil.Error) as error:
            answer = type(error).__name__
        self.done.append(f"{change.__name__}: {answer}")
        if not isinstance(answer, str) and not answer[-1]:
            self.count[change.__name__] += 1

    def inside(self, *command) -> tuple:
        return (*map(str, command), self.space.run(*command))

    def over(self, *command) -> tuple:
        # Without its stored pages a vault has nothing to compare, so most often another copy of it covers the root.
        if command[2] is None and self.draw.random() < 0.95:
            if command[1] in (self.root, self.second):
                command = (self.draw.choice((self.root, self.twin)), *command[1:])
            elif command[1] == self.above:
                command = (self.twin.parent, *command[1:])
        found = self.inside("mount", *command)
        if not found[-1]:
            self.mounted.append(command[1])
        return found

    def do_bind(self) -> tuple:
        return self.over(self.source(), self.target(), None, BIND)

    def do_bind_with_all_below(self) -> tuple:
        return self.over(self.source(), self.target(), None, BIND | REC)

    def do_drive(self) -> tuple:
        target = self.target() if self.draw.random() < 0.1 else self.folder()
        found = self.over("t", target, "tmpfs", 0)
        if not found[-1] and self.draw.random() < 0.7:
            self.space.run("touch", self.page(target))
        return found

    def do_bind_a_file(self) -> tuple:
        files = [Path(at) / name for ground in self.grounds for at, _, names in os.walk(ground) for name in names]
        if len(files) < 2:
            return "no files",
        return self.over(self.draw.choice(files), self.draw.choice(files), None, BIND)

    def do_bind_the_root_elsewhere(self) -> tuple:
        return self.over(self.root, self.second, None, BIND)

    def do_umount(self) -> tuple:
        if not self.mounted:
            return "nothing",
        at = self.mounted.pop(self.draw.randrange(len(self.mounted)))
        return self.inside("umount", at, self.draw.choice((0, 0, LAZY)))

    def do_umount_the_last(self) -> tuple:
        return self.inside("umount", self.mounted.pop(), self.draw.choice((0, LAZY))) if self.mounted else ("nothing",)

    def do_move_a_mount(self) -> tuple:
        if not self.mounted:
            return "nothing",
        source, target = self.draw.choice(self.mounted), self.target()
        found = self.inside("mount", source, target, None, MOVE)
        if not found[-1]:
            self.mounted.remove(source)
            self.mounted.append(target)
        return found

    def do_share(self) -> tuple:
        return self.inside("mount", None, "/", None, REC | self.draw.choice((SHARED, PRIVATE)))

    def do_rename_above_the_root(self) -> tuple:
        """The folder above the vault gets another name and its old one again, with a change of the mounts between."""
        gone = self.above.with_name("renamed")
        found = self.inside("rename", self.above, gone)
        if found[-1]:
            return found
        if self.draw.random() < 0.5:
            self.over("t", self.other, "tmpfs", 0)
        return self.inside("rename", gone, self.above)

    def do_point_the_link(self) -> tuple:
        point(self.link, self.draw.choice((self.root, self.root, self.second)))
        return "point", None

    def do_rename_a_folder(self) -> tuple:
        """Also one that holds a mount, or from beside the vault into it."""
        source, target = self.folder(), self.folder() / self.draw.choice(("quay", "tide log", ".git", "pier"))
        if source in (*self.grounds, self.away):
            return "a ground",
        if self.draw.random() < 0.5:
            return self.inside("rename", source, target)
        os.rename(source, target)
        return "rename outside", str(source), str(target), 0

    def do_exchange_folders(self) -> tuple:
        source, target = self.folder(), self.folder()
        if {source, target} & {*self.grounds, self.away}:
            return "a ground",
        return self.inside("exchange", source, target)

    def do_page_below_the_mounts(self) -> tuple:
        page = self.page(self.folder())
        page.touch(exist_ok=False)
        return "touch outside", str(page), 0

    do_page_below_the_mounts_too = do_page_below_the_mounts

    def do_page_above_the_mounts(self) -> tuple:
        return self.inside("touch", self.page(self.target()))

    def do_unlink(self) -> tuple:
        files = [Path(at) / name for ground in self.grounds for at, _, names in os.walk(ground) for name in names]
        if not files:
            return "no files",
        file = self.draw.choice(files)
        if self.draw.random() < 0.5:
            return self.inside("unlink", file)
        file.unlink()
        return "unlink outside", str(file), 0

    do_unlink_too = do_unlink

    def do_make_a_folder(self) -> tuple:
        folder = self.folder() / self.draw.choice(("quay", "pier", "tide log", ".git"))
        folder.mkdir()
        self.page(folder).touch()
        return "mkdir outside", str(folder), 0

    def do_remove_a_folder(self) -> tuple:
        """Outside of the namespace a folder goes although something is mounted on it."""
        folder = self.folder()
        if folder in (*self.grounds, self.away):
            return "a ground",
        shutil.rmtree(folder)
        return "rmtree outside", str(folder), 0

    def clear(self) -> None:
        """Take every mount away again, and keep the folders few."""
        self.inside("mount", None, "/", None, REC | PRIVATE)
        while places := self.space.run("places", self.above.parent):
            for place in reversed(places):
                self.space.run("umount", place, LAZY)
        self.mounted.clear()
        for ground in (*self.grounds, self.away):
            if sum(len(names) + len(files) for _, names, files in os.walk(ground)) > 40:
                shutil.rmtree(ground)
                (ground / "quay" / "inner").mkdir(parents=True)
        self.over(self.root, self.second, None, BIND)

    def taken(self) -> set[str]:
        """The names that a file outside the store has too, by a walk of this test's own within the namespace."""
        found, taken = self.space.run("names", f"{self.link}/"), set()
        if isinstance(found, int):
            return set(ASKED)
        for path in found:
            *folders, name = path.split("/")
            dotted = [at for at in folders if at[0] == "."]
            # No scan enters a hidden folder. A part folder and a frame folder have a dot too, and their pages are read.
            hidden = any(not at.endswith((".parts", ".frames")) for at in dotted)
            if not name.endswith(".md") or hidden or folders[:1] == ["Knowledge Base"] and not dotted:
                continue
            # The vault can be mounted within itself, and then its stored pages are files outside the store too.
            stem = name[:-3]
            if stem.startswith("stored-"):
                taken |= {NAMES[int(stem[7:])]} | ({stem} if stem in ASKED else set())
            taken |= {stem} & set(NAMES)
        return taken


def replies(engine: Engine) -> dict[str, str]:
    """What the engine says to each name: `served`, or the reason of its refusal."""
    found = {name: engine.ask(name) for name in ASKED}
    return {name: reply.reason or reply.status for name, reply in found.items()}


def hunt(world: World, space: Space, folder: Path, seed: int, seconds: float, tally: Counter) -> None:  # noqa: F811
    """Mount and rename while an engine reads and between its reads. At each quiet point it must find what an engine that
    has just started finds, and what a walk of this test's own finds."""
    above, link = folder / "above", folder / "link"
    above.mkdir(parents=True)
    for root in (above / "vault", folder / "twin" / "vault"):
        shutil.copytree(world.root, root)
        for at in range(80):
            (root / "Pictures" / str(at)).mkdir(parents=True)
    link.symlink_to(above / "vault")
    mounter, draw, ends = Mounter(space, above, link, seed), random.Random(seed), time.monotonic() + seconds
    mounter.clear()
    kept, walking, turn = world.start(link), None, 0
    while time.monotonic() < ends:
        turn += 1
        mounter.done.clear()
        within, name, asking = draw.random() < 0.5, draw.choice(NAMES), threading.Event()

        def ask(engine=kept, asking=asking, name=name) -> None:
            while not asking.is_set():
                assert engine.ask(name).status in ("served", "not_served")

        asked = threading.Thread(target=ask)
        if within:
            asked.start()
        for _ in range(draw.choice((1, 1, 2, 3, 6))):
            halted = within and draw.random() < 0.5
            if halted:
                time.sleep(draw.random() * 0.02)
                kept.signal(signal.SIGSTOP)
            try:
                for _ in range(draw.choice((1, 2, 3))):
                    mounter.change()
            finally:
                if halted:
                    kept.signal(signal.SIGCONT)
        if draw.random() < 0.4:
            # What came is gone before the next read, so only the folders below the mounts can have changed.
            mounter.clear()
            mounter.done.append("clear")
        asking.set()
        if within:
            asked.join()
        if walking is not None:
            walking.end()
            world.engines.remove(walking)
        after = f"seed {seed}, turn {turn}, within {within}: " + "\n".join(mounter.done)
        walking = world.start(link)
        held, again, read = replies(kept), replies(kept), replies(walking)
        assert (held, again) == (read, read), f"the kept listing, twice, then a new engine; {after}"
        if not set(read.values()) <= {"served", "name_unresolved"}:
            # Something without a store's folders covers the vault, and then no read comes as far as the listing.
            tally["no vault"] += 1
            mounter.clear()
            continue
        own = {name for name, reply in read.items() if reply != "served"}
        assert own == mounter.taken(), f"the engines, then a walk of the test's own; {after}"
        state = kept.client.listing()
        tally.update({"compared": 1, state: 1, "some names taken": 0 < len(own) < len(ASKED), "within": within,
                      "mounted": bool(space.run("places", mounter.above.parent))})
        tally["kept with a gap"] += state == "kept" and max(kept.watches().values()) > len(kept.watches())
        if len(mounter.mounted) > 8 or draw.random() < 0.2:
            mounter.clear()
        if state == "walks":
            # It keeps nothing for some minutes now, so the next turns go on with another.
            kept.end()
            world.engines.remove(kept)
            kept = world.start(link)
            replies(kept)
    mounter.clear()
    tally.update(mounter.count)


@needs_namespaces
def test_a_kept_listing_answers_as_a_walk_after_drawn_mounts(world, space, tmp_path):  # noqa: F811
    """Catches a file that a read by name leaves out, or still counts, after a mount that came, moved or went, between two
    reads or within one."""
    tally: Counter = Counter()
    hunt(world, space, tmp_path / "hunt", seed=20261224, seconds=35, tally=tally)
    assert tally["compared"] >= 40 and tally["kept"] >= 20 and tally["walks"] >= 5, tally
    assert tally["some names taken"] >= 20 and tally["do_bind"] and tally["do_drive"] and tally["do_umount"], tally


@needs_namespaces
@pytest.mark.parametrize("folder", [
    pytest.param("above", id="the folder above the vault"),
    pytest.param("above/vault", id="the vault"),
])
def test_a_mount_is_seen_although_the_vault_has_another_name_for_a_moment(world, space, tmp_path, folder):  # noqa: F811
    """Catches an engine that never finds out about a drive in the vault. A program renames the vault, or the folder above
    it, and renames it back, just while the engine looks for new mounts: the kernel's table then has the drive below the
    other name. The kernel tells of a change once, so a page is read by its name as the only one from then on, although a
    file on the drive has that name too."""
    root, gone = tmp_path / "above" / "vault", tmp_path / "renamed"
    root.parent.mkdir()
    shutil.copytree(world.root, root)
    (root / "Drive").mkdir()
    folder = tmp_path / folder
    engine = world.start(root)
    for turn in range(60):
        assert engine.taken() == set()
        space.run("mount", "t", root / "Drive", "tmpfs", 0)
        space.run("touch", root / "Drive" / f"{NAMES[0]}.md")
        done = threading.Event()

        def rename(done=done) -> None:
            while not done.is_set():
                os.rename(folder, gone)
                os.rename(gone, folder)

        renamed = threading.Thread(target=rename)
        renamed.start()
        for _ in range(3):
            engine.ask(NAMES[0])
        done.set()
        renamed.join()
        # Nothing changes any more, and the drive is still there.
        assert (turn, engine.taken()) == (turn, {NAMES[0]}), "the engine does not know of the drive"
        space.run("umount", root / "Drive", 0)
        if engine.client.listing() == "walks":
            engine.end()
            world.engines.remove(engine)
            engine = world.start(root)


@needs_namespaces
def test_a_mount_seen_elsewhere_is_seen_when_it_moves_into_the_vault(world, space, tmp_path):  # noqa: F811
    """Catches an engine that reads only what is new in the kernel's table of mounts. A drive that stood elsewhere is moved
    into the vault, and a page is read by its name as the only one, although a file on the drive has that name too."""
    drive, elsewhere = world.root / "Drive", tmp_path / "elsewhere"
    drive.mkdir()
    elsewhere.mkdir()
    engine = world.start()
    assert engine.taken() == set()
    space.run("mount", None, "/", None, REC | PRIVATE)
    assert space.run("mount", "t", elsewhere, "tmpfs", 0) == 0
    space.run("touch", elsewhere / f"{NAMES[0]}.md")
    assert (engine.taken(), engine.client.listing()) == (set(), "kept")
    assert space.run("mount", elsewhere, drive, None, MOVE) == 0
    assert engine.taken() == {NAMES[0]}


@needs_namespaces
def test_a_mount_is_seen_in_a_vault_of_another_mount_namespace(world, space, tmp_path):  # noqa: F811
    """Catches a listing that is kept where the engine's own table does not name the mounts. The path of the vault goes
    through `/proc/PID/root`, as into a container. A drive that is mounted there comes with no event and no line in the
    table, so a page is read by its name as the only one, although a file on the drive has that name too."""
    (world.root / "Drive").mkdir()
    world.binary = space.binary
    root = Path(f"/proc/{space.held.pid}/root{world.root}")
    engine = world.start(root)
    assert engine.taken() == set()
    space.run("mount", "t", world.root / "Drive", "tmpfs", 0)
    space.run("touch", world.root / "Drive" / f"{NAMES[0]}.md")
    assert world.start(root).taken() == {NAMES[0]}, "a walk finds the file"
    assert engine.taken() == {NAMES[0]}, "the engine did not see that a drive is mounted below the root now"


def test_a_folder_that_may_no_longer_be_read_is_not_answered_from_memory(world):  # noqa: F811
    """Catches an engine that takes no event for the rights of a folder. A person closes a folder, and the engine goes on
    with the names that it kept, where a walk ends at that folder."""
    # Without a page in it, for the engine reads each page's title anew.
    folder = world.root / "Closed"
    folder.mkdir()
    engine = world.start()
    assert engine.taken() == set()
    folder.chmod(0o000)
    try:
        if os.access(folder, os.R_OK):
            pytest.skip("this user reads every folder")
        assert world.start().taken() == set(ASKED), "a walk ends at the folder"
        assert engine.taken() == set(ASKED)
    finally:
        folder.chmod(0o700)
    assert engine.taken() == set()


#: Refuses one system call with "permission denied", and becomes the engine.
REFUSING = """
import ctypes, os, struct, sys
rows = ((0x20, 0, 0, 0), (0x15, 1, 0, int(sys.argv[1])), (0x06, 0, 0, 0x7FFF0000), (0x06, 0, 0, 0x00050000 | 13))
held = ctypes.create_string_buffer(b"".join(struct.pack("HBBI", *row) for row in rows))
libc = ctypes.CDLL(None, use_errno=True)
assert libc.prctl(38, 1, 0, 0, 0) == 0
assert libc.prctl(22, 2, struct.pack("HxxxxxxQ", len(rows), ctypes.addressof(held)), 0, 0) == 0
os.execv(sys.argv[2], sys.argv[2:])
"""


@pytest.mark.skipif(platform.machine() not in WATCH, reason="the number of the call is not known here")
def test_an_engine_that_may_read_a_folder_but_not_watch_it_walks(world, tmp_path):  # noqa: F811
    """Catches an engine that takes a refused watch for a closed folder. SELinux has a right of its own for a watch and
    answers "permission denied" without it. Then each read of a page by its name is refused, for good, where the engine
    could walk."""
    (tmp_path / "refusing.py").write_text(REFUSING)
    into = tmp_path / "engine.sh"
    into.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{tmp_path}/refusing.py" {WATCH[platform.machine()]} '
                    f'"{world.binary}" "$@"\n')
    into.chmod(0o755)
    world.binary = into
    engine = world.start()
    assert engine.taken() == set()
    loose(world, 0)
    assert engine.taken() == {NAMES[0]}


def test_a_door_calls_a_listing_warmed_only_when_it_is_whole(world, monkeypatch):  # noqa: F811
    """Catches a door whose status says that the vault's folders are listed, while the walk ended at a name that is no text
    and the engine refuses every read of a page by its name."""
    folder = os.fsencode(world.root) + b"/Outside"
    os.mkdir(folder)
    os.mkdir(folder + b"/z\xff")
    engine = world.start()
    monkeypatch.setattr(read_engine_client, "client", lambda: engine.client)
    assert read_door_serve._list_folders(lambda: engine.ask("evermatter-door-warm-up").reason) != "warmed"  # noqa: SLF001
    assert engine.taken() == set(ASKED)
