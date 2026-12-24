"""The engine's `review_state::state` replaces the review state beside Python's writers, under the same locks.

The engine's test binary saves decisions in the vault of a test, with the lock files that Python names. Writers of both
kinds run at once, and each one notes the file that it made while it still holds the lock. Python alone then repeats all
decisions in that order and has to make every one of those files. Other tests stop or kill the engine at a named point.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_state_writers.py``. It builds
the engine's test binary with cargo, or uses the one that ``EVERMATTER_SAVE_TEST_BINARY`` names. As a script, this file
is the Python writer of its own tests.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import random
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from test_review_state_parity import (  # noqa: F401
    ITEM,
    OTHER,
    SIGNAL,
    binary,
    decide,
    record,
    rules,
    state,
    stored,
)

from evermatter import (
    deferred_index,
    dreamer_families,
    due_state,
    held_fs,
    mutation_lock,
    reserved_paths,
    review_state,
    state_paths,
    vocabulary_review_index,
    writer_lease,
)
from evermatter.cli_ops import OpError

#: Without the plugin `conftest` there is no such fixture, and no test then writes in the state folder of this account.
pytestmark = [pytest.mark.usefixtures("_isolate_state_root"), pytest.mark.timeout(120), pytest.mark.skipif(sys.platform != "linux", reason="Python holds files on Linux only")]

DRIVER = "review_state::state::tests::decide_the_calls"
CALLS, ANSWERS = "EVERMATTER_REVIEW_CALLS", "EVERMATTER_REVIEW_ANSWERS"
EACH_WRITER = 70
OLD = stored(state(records={f"{OTHER}:{SIGNAL}": record()}))
#: Each point of a save, and whether the new file stands when the process dies there.
POINTS = {"begun": False, "locked": False, "read": False, "written": False, "staged": False, "renamed": True, "flushed": True}


# --- the two writers ----------------------------------------------------------------------------


def new_vault(folder: Path, content: bytes | None = OLD) -> review_state.ReviewStateStore:
    folder.mkdir()
    state_paths.ensure_vault_state_dir(folder)
    store = review_state.ReviewStateStore(folder)
    if content is not None:
        store.path.write_bytes(content)
        store.path.chmod(0o600)
    return store


def coordinators(store: review_state.ReviewStateStore) -> dict[str, mutation_lock.VaultMutationCoordinator]:
    """The state lock and the domain lock. The tests of exclusion take both by Python's own functions."""
    vault = mutation_lock.canonical_mutation_identity(store.vault_root)
    return {
        "state": mutation_lock.VaultMutationCoordinator(state_paths.state_store_root(), f"review-state:{store.path}"),
        "domain": writer_lease.active_manager()._mutation_coordinator_for(f"reserved-identity-v1:review-state:{vault}"),
    }


def place(store: review_state.ReviewStateStore, wait: float | None = None) -> dict[str, Any]:
    """`review_state::state::Place`, as Python has to give it."""
    return {"file": str(store.path), **{name: {
        "lock": str(lock.lock_path), "metadata_lock": str(lock.metadata_lock_path), "holder": str(lock.metadata_path),
        "wait_ms": int((lock.timeout_seconds if wait is None else wait) * 1000), "poll_ms": int(lock.poll_interval_seconds * 1000),
    } for name, lock in coordinators(store).items()}}


class Engine:
    """The engine's test binary with some decisions to save."""

    def __init__(self, program: str, store: review_state.ReviewStateStore, *decisions: dict[str, Any], names: list[str] | None = None,
                 wait: float | None = None, at: tuple[str, str] | None = None, patient: bool = False, order: Path | None = None,
                 limit: int | None = None, env: dict[str, str] | None = None) -> None:
        given = rules() | ({} if limit is None else {"state_read_limit": limit})
        calls = store.vault_root / f"calls-{time.monotonic_ns()}.json"
        calls.write_text(json.dumps({
            "place": place(store, wait), "rules": given, "is_patient": patient, "at": at, "order": None if order is None else str(order),
            "decisions": list(zip(names or [str(n) for n in range(len(decisions))], decisions, strict=True))}), encoding="utf-8")
        reader, writer = os.pipe()
        self.process = subprocess.Popen(  # noqa: S603
            [program, "--exact", DRIVER, "--ignored", "--nocapture"], pass_fds=(writer,), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            env={**os.environ, **(env or {}), CALLS: str(calls), ANSWERS: str(writer)})
        os.close(writer)
        self.answers = os.fdopen(reader)

    def stopped(self) -> Engine:
        assert json.loads(self.answers.readline()) == "stopped"
        return self

    def go_on(self) -> None:
        assert self.process.stdin
        self.process.stdin.write(b"\n")
        self.process.stdin.flush()

    def ended(self) -> list[dict[str, Any]]:
        with self.answers:
            lines = [json.loads(line) for line in self.answers]
        assert self.process.stdin
        self.process.stdin.close()
        self.process.wait(30)
        return lines


def engine_saves(program: str, store: review_state.ReviewStateStore, decision: dict[str, Any], **more: Any) -> dict[str, Any]:
    [answer] = Engine(program, store, decision, **more).ended()
    return answer


def python_saves(store: review_state.ReviewStateStore, decision: dict[str, Any]) -> dict[str, Any]:
    asked = {**decision, "now": dt.datetime.fromisoformat(decision["now"])}
    return store.apply(asked.pop("review_id"), asked.pop("fingerprint"), **asked)


def python_code(store: review_state.ReviewStateStore, decision: dict[str, Any]) -> str | None:
    """The code of Python's refusal, or none."""
    try:
        python_saves(store, decision)
    except OpError as error:
        return error.code
    except (ValueError, RuntimeError, OSError) as error:
        return str(error).partition(":")[0]
    return None


def python_writer() -> None:
    """Save the decisions of a file, as the engine's test does, and note each new file inside the lock."""
    given = json.loads(Path(os.environ[CALLS]).read_text(encoding="utf-8"))
    store, name = review_state.ReviewStateStore(Path(given["vault"])), ""
    write = store._write

    def noted(payload: dict[str, Any], **more: Any) -> None:
        write(payload, **more)
        with open(given["order"], "a", encoding="utf-8") as order:
            order.write(f"{name} {hashlib.sha256(store.path.read_bytes()).hexdigest()}\n")

    store._write = noted  # type: ignore[method-assign]
    if given.get("alone"):
        vocabulary_review_index.publish_delta = lambda *_, **__: None  # its SQLite flushes files of its own
    print("ready", flush=True)
    for name, decision in given["decisions"]:  # noqa: B007 -- `noted` reads the name
        while (code := python_code(store, decision)) == "MUTATION_BUSY":
            pass
        assert code is None, code
        time.sleep(0.005)  # the others get a turn


def python_process(store: review_state.ReviewStateStore, decisions: list[dict[str, Any]], names: list[str], order: Path, *,
                   env: dict[str, str] | None = None, alone: bool = False) -> subprocess.Popen[str]:
    calls = store.vault_root / f"calls-{time.monotonic_ns()}.json"
    calls.write_text(json.dumps({"vault": str(store.vault_root), "order": str(order), "alone": alone,
                                 "decisions": list(zip(names, decisions, strict=True))}), encoding="utf-8")
    made = subprocess.Popen([sys.executable, __file__], stdout=subprocess.PIPE, text=True,  # noqa: S603
                            env={**os.environ, **(env or {}), CALLS: str(calls)})
    assert made.stdout and made.stdout.readline() == "ready\n"
    return made


@contextlib.contextmanager
def domain_held(store: review_state.ReviewStateStore) -> Iterator[None]:
    with (reserved_paths._subsystem_authority_scope("review_state"), reserved_paths._identity_coordination_scope(
            store.vault_root, descriptor_ids=("review-state",), identity_may_change=False)):
        yield


@contextlib.contextmanager
def held_by_a_thread(hold: Callable[[], contextlib.AbstractContextManager[None]]) -> Iterator[None]:
    """A Python writer beside this thread."""
    is_held, may_end = threading.Event(), threading.Event()

    def run() -> None:
        with hold():
            is_held.set()
            may_end.wait(30)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert is_held.wait(10)
        yield
    finally:
        may_end.set()
        thread.join()


def temporaries(store: review_state.ReviewStateStore) -> list[str]:
    return [name for name in os.listdir(store.path.parent) if held_fs.is_publish_temporary(name)]


# --- two writers at once ------------------------------------------------------------------------


def drawn(writer: int, place: int) -> dict[str, Any]:
    """A decision on an item that all writers share, or on one of its own."""
    draw = random.Random(writer * 1000 + place)  # noqa: S311 -- invented cases, no secret
    shared = draw.random() < 0.5
    item = f"{draw.randrange(3) if shared else 1000 * (writer + 1) + place:024x}"
    action = draw.choice(["dismiss", "dismiss", "snooze", "competing", "reopen"]) if shared else "dismiss"
    moment = dt.datetime(2026, 7, 10, 12, writer, tzinfo=dt.UTC) + dt.timedelta(milliseconds=place)
    return decide(action, review_id=item, fingerprint=f"{draw.randrange(4):024x}", until="2026-09-01" if action == "snooze" else None,
                  why=f"handled: writer {writer}, call {place}", family="stale_review", now=moment.isoformat())


@pytest.mark.parametrize("kinds", [("engine",) * 3, ("engine", "engine", "python", "python")], ids=["engines", "both"])
def test_no_decision_of_two_writers_is_lost_or_doubled(binary, tmp_path, kinds):  # noqa: F811
    """Catches a decision that is lost or saved twice, and a file that Python alone would not have written."""
    store, order = new_vault(tmp_path / "shared"), tmp_path / "order"
    asked = {f"{writer}:{place}": drawn(writer, place) for writer in range(len(kinds)) for place in range(EACH_WRITER)}
    assert len(asked) >= 200
    engines, pythons = [], []
    with store.locked():  # every writer is there before the first one saves
        for writer, kind in enumerate(kinds):
            names = [name for name in asked if name.startswith(f"{writer}:")]
            decisions = [asked[name] for name in names]
            if kind == "python":
                pythons.append(python_process(store, decisions, names, order))
            else:
                engines.append(Engine(binary, store, *decisions, names=names, patient=True, order=order))
    replies = {answer["name"]: answer["reply"] for engine in engines for answer in engine.ended()}
    assert [process.wait(60) for process in pythons] == [0] * len(pythons)

    done = [line.split() for line in order.read_text(encoding="utf-8").splitlines()]
    assert sorted(name for name, _ in done) == sorted(asked)
    turns = sum(one[0].split(":")[0] != two[0].split(":")[0] for one, two in zip(done, done[1:], strict=False))
    print(f"{len(done)} decisions, {turns} times another writer than before")
    assert turns >= 40, "the writers did not meet"
    alone = new_vault(tmp_path / "alone")
    for name, digest in done:
        reply = json.dumps(python_saves(alone, asked[name]), ensure_ascii=False)
        assert hashlib.sha256(alone.path.read_bytes()).hexdigest() == digest, f"the file after {name}"
        assert replies.get(name, reply) == reply
    assert store.path.read_bytes() == alone.path.read_bytes()
    assert len(replies) == EACH_WRITER * kinds.count("engine")
    assert not temporaries(store)


def test_the_same_call_twice_is_python_s_same_call_twice(binary, tmp_path):  # noqa: F811
    ours, theirs = new_vault(tmp_path / "ours", None), new_vault(tmp_path / "theirs", None)
    for _ in range(2):
        answer = engine_saves(binary, ours, decide())
        assert answer["reply"] == json.dumps(python_saves(theirs, decide()))
        assert ours.path.read_bytes() == theirs.path.read_bytes()
    assert len(ours.load()["records"]) == 1


def test_a_stamp_waits_for_the_engine_as_for_a_python_writer(binary, tmp_path):  # noqa: F811
    """Catches a `record_surfaced` that waits for the engine, or that writes over its decision."""
    entry, now = [(OTHER, "seen", "stale_review")], dt.datetime(2026, 7, 10, tzinfo=dt.UTC)

    def surfaced(store: review_state.ReviewStateStore) -> Any:
        began = time.monotonic()
        said = review_state.record_surfaced(store.vault_root, entry, surface="review", now=now, return_success=True)
        assert time.monotonic() - began < 1
        return said

    beside_python, store = new_vault(tmp_path / "beside_python"), new_vault(tmp_path / "beside_engine")
    with held_by_a_thread(beside_python.locked):
        wanted = surfaced(beside_python)
    engine = Engine(binary, store, decide(), at=("stop", "locked")).stopped()
    assert surfaced(store) == wanted
    assert wanted[1] is False
    assert store.path.read_bytes() == OLD
    engine.go_on()
    assert "reply" in engine.ended()[0]
    assert surfaced(store)[1] is True
    payload = store.load()
    assert f"{ITEM}:{SIGNAL}" in payload["records"] and f"{OTHER}:seen" in payload["surfaced"]


# --- who keeps whom out -------------------------------------------------------------------------


def test_python_keeps_the_engine_out(binary, tmp_path):  # noqa: F811
    """Catches a lock that the engine leaves out, takes in another file, or waits for longer or shorter than asked."""
    store = new_vault(tmp_path / "vault")

    @contextlib.contextmanager
    def turn_held(name: str) -> Iterator[None]:
        with open(coordinators(store)[name].metadata_lock_path, "ab") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield

    holds = [(store.locked, "state_busy"), (lambda: domain_held(store), "domain_busy"),
             (lambda: turn_held("state"), "state_busy"), (lambda: turn_held("domain"), "domain_busy")]
    for hold, refused in holds:
        with held_by_a_thread(hold):
            began = time.monotonic()
            assert engine_saves(binary, store, decide(), wait=0.4) == {"name": "0", "refused": refused}
            assert 0.4 <= time.monotonic() - began < 2
        assert store.path.read_bytes() == OLD
    with held_by_a_thread(store.locked):  # one that ends in time is waited for
        engine = Engine(binary, store, decide())
        time.sleep(0.3)
        assert store.path.read_bytes() == OLD
    assert "reply" in engine.ended()[0]


def test_the_engine_keeps_python_out(binary, tmp_path, monkeypatch):  # noqa: F811
    """Catches a lock that the engine takes too late, or gives back before its file is in place."""
    monkeypatch.setattr(writer_lease.active_manager(), "_mutation_timeout_seconds", 0.2)
    for point in POINTS:
        store = new_vault(tmp_path / point)
        engine = Engine(binary, store, decide(), at=("stop", point)).stopped()
        found = {}
        for name, hold in (("state", lambda store=store: store.locked(timeout_seconds=0.2)), ("domain", lambda store=store: domain_held(store))):
            try:
                with hold():
                    found[name] = "free"
            except OpError as error:
                found[name] = error.code
        assert found == {"state": "free" if point == "begun" else "MUTATION_BUSY",
                         "domain": "free" if point in {"begun", "locked"} else "MUTATION_BUSY"}, point
        engine.go_on()
        assert "reply" in engine.ended()[0]


def test_a_writer_without_the_lock_is_not_written_over(binary, tmp_path):  # noqa: F811
    store = new_vault(tmp_path / "vault")
    engine = Engine(binary, store, decide(), at=("stop", "read")).stopped()
    other = store.path.with_name("other")
    other.write_bytes(stored(state()))
    other.replace(store.path)
    engine.go_on()
    assert engine.ended() == [{"name": "0", "refused": "state_changed"}]
    assert store.path.read_bytes() == stored(state())
    assert not temporaries(store)


def test_a_folder_that_was_exchanged_gets_no_file(binary, tmp_path):  # noqa: F811
    """Catches a decision that is reported as saved and lies in a folder that nobody reads."""
    store = new_vault(tmp_path / "vault")
    engine = Engine(binary, store, decide(), at=("stop", "read")).stopped()
    moved = store.path.parent.rename(store.path.parent.with_name("moved"))
    store.path.parent.mkdir()
    engine.go_on()
    assert engine.ended() == [{"name": "0", "refused": "state_changed"}]
    assert not store.path.exists() and (moved / store.path.name).read_bytes() == OLD


def test_a_decision_whose_file_was_replaced_at_once_is_not_reported_as_saved(binary, tmp_path):  # noqa: F811
    store = new_vault(tmp_path / "vault")
    engine = Engine(binary, store, decide(), at=("stop", "renamed")).stopped()
    other = store.path.with_name("other")
    other.write_bytes(OLD)
    other.replace(store.path)
    engine.go_on()
    assert engine.ended() == [{"name": "0", "unsettled": True}]


# --- a process that dies, and what it leaves ----------------------------------------------------


@pytest.mark.parametrize("content", [None, OLD], ids=["first_file", "replacement"])
def test_a_killed_engine_leaves_the_old_file_or_the_new_one(binary, tmp_path, content):  # noqa: F811
    twin = new_vault(tmp_path / "twin", content)
    python_saves(twin, decide())
    new = twin.path.read_bytes()
    again = decide("competing", review_id=OTHER, fingerprint="later")
    for point, is_new in POINTS.items():
        store = new_vault(tmp_path / point, content)
        engine = Engine(binary, store, decide(), at=("die", point))
        assert engine.ended() == []
        assert engine.process.returncode == -signal.SIGKILL
        found = store.path.read_bytes() if store.path.exists() else None
        assert found == (new if is_new else content), point
        left = temporaries(store)
        assert len(left) == (point in {"written", "staged"}), point
        assert all(reserved_paths.classify_logical(name).blocked for name in left)

        twin.path.unlink(missing_ok=True)
        if found is not None:
            twin.path.write_bytes(found)
        began = time.monotonic()
        assert python_saves(store, again) == python_saves(twin, again)
        assert time.monotonic() - began < 2, point
        assert store.path.read_bytes() == twin.path.read_bytes()
        assert review_state.record_surfaced(store.vault_root, [(ITEM, "seen")], surface="review", return_success=True)[1]
        assert "reply" in engine_saves(binary, store, decide()), point


def test_a_lock_file_that_is_left_over_is_taken_and_a_folder_is_refused(binary, tmp_path):  # noqa: F811
    def listing(store: review_state.ReviewStateStore) -> list[tuple[int, bytes] | None]:
        paths = [path for lock in coordinators(store).values() for path in (lock.lock_path, lock.metadata_lock_path, lock.metadata_path)]
        return [(stat.S_IMODE(path.stat().st_mode), path.read_bytes()) if path.exists() else None for path in paths]

    ours, theirs = new_vault(tmp_path / "ours"), new_vault(tmp_path / "theirs")
    engine_saves(binary, ours, decide())
    python_saves(theirs, decide())
    assert listing(ours) == listing(theirs)
    assert [each is None for each in listing(ours)] == [False, False, True] * 2

    for lock in coordinators(ours).values():  # a holder that died
        lock.metadata_path.write_text('{"schema": 1}', encoding="utf-8")
    Engine(binary, ours, decide(), at=("die", "read")).ended()
    assert "reply" in engine_saves(binary, ours, decide(), wait=0.2)
    assert listing(ours) == listing(theirs)

    for kind in ("state", "domain"):
        for file in ("lock_path", "metadata_lock_path", "metadata_path"):
            store = new_vault(tmp_path / f"{kind}_{file}")
            getattr(coordinators(store)[kind], file).mkdir(parents=True)
            assert engine_saves(binary, store, decide()) == {"name": "0", "refused": "lock_unavailable"}
            assert python_code(store, decide()) is not None, (kind, file)
            assert store.path.read_bytes() == OLD


# --- how the file is read and put in place ------------------------------------------------------


def _linked(path: Path) -> None:
    path.rename(path.with_name("elsewhere"))
    path.symlink_to("elsewhere")


def _dangling(path: Path) -> None:
    path.unlink()
    path.symlink_to("nowhere")


def _folder(path: Path) -> None:
    path.unlink()
    path.mkdir()


def _pipe(path: Path) -> None:
    path.unlink()
    os.mkfifo(path)


def _linked_folder(path: Path) -> None:
    path.parent.rename(path.parent.with_name("moved"))
    path.parent.symlink_to("moved")


#: What stands at the state's name, and how the engine refuses it. Python refuses each of these too.
UNREADABLE: dict[str, tuple[Callable[[Path], Any], str]] = {
    "empty": (lambda path: path.write_bytes(b""), "state_unreadable"),
    "no_json": (lambda path: path.write_bytes(b"fog at the pier"), "state_unreadable"),
    "newer": (lambda path: path.write_bytes(stored(state(5))), "state_invalid"),
    "too_large": (lambda path: path.write_bytes(OLD + b" " * 4096), "state_too_large"),
    "link": (_linked, "state_unsafe"),
    "link_to_nothing": (_dangling, "state_unsafe"),
    "second_name": (lambda path: os.link(path, path.with_name("second")), "state_unsafe"),
    "folder": (_folder, "state_unsafe"),
    "pipe": (_pipe, "state_unsafe"),
    "closed": (lambda path: path.chmod(0), "state_unsafe"),
    "linked_folder": (_linked_folder, "state_unsafe"),
}


def _seen(path: Path) -> Any:
    info = path.lstat()
    return info.st_ino, info.st_mode, info.st_nlink, info.st_mtime_ns, sorted(os.listdir(path.parent))


def test_a_state_that_python_refuses_is_refused_and_left_alone(binary, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(review_state, "_STATE_READ_LIMIT", 4096)
    for name, (spoil, refused) in UNREADABLE.items():
        if name == "closed" and os.geteuid() == 0:
            continue  # root reads it all the same
        store = new_vault(tmp_path / name)
        spoil(store.path)
        before = _seen(store.path)
        assert engine_saves(binary, store, decide(), limit=4096) == {"name": "0", "refused": refused}, name
        assert _seen(store.path) == before, name
        assert python_code(store, decide()) == "REVIEW_STATE_INVALID", name


def test_a_state_that_python_takes_is_taken(binary, tmp_path, monkeypatch):  # noqa: F811
    """Python looks at no mode and no owner, and gives the new file its own."""
    monkeypatch.setattr(review_state, "_STATE_READ_LIMIT", 4096)
    takes: dict[str, tuple[bytes | None, int]] = {
        "none": (None, 0), "open_to_all": (OLD, 0o666), "read_only": (OLD, 0o400), "old_version": (stored({"version": 1, "records": {}}), 0o600),
        "just_small_enough": (OLD[:-1] + b" " * (4096 - len(OLD)) + b"\n", 0o600)}
    for name, (content, mode) in takes.items():
        ours, theirs = new_vault(tmp_path / f"ours_{name}", content), new_vault(tmp_path / f"theirs_{name}", content)
        for store in (ours, theirs):
            if content is not None:
                store.path.chmod(mode)
        answer = engine_saves(binary, ours, decide(), limit=4096)
        assert answer.get("reply") == json.dumps(python_saves(theirs, decide())), name
        assert ours.path.read_bytes() == theirs.path.read_bytes(), name
        assert [stat.S_IMODE(store.path.stat().st_mode) for store in (ours, theirs)] == [0o600] * 2
        assert ours.path.stat().st_nlink == 1
        assert not temporaries(ours)


def test_a_call_that_python_refuses_waits_for_no_lock(binary, tmp_path):  # noqa: F811
    store = new_vault(tmp_path / "vault")
    with held_by_a_thread(store.locked):
        assert engine_saves(binary, store, decide("archive")) == {"name": "0", "refused": "action"}


def test_a_folder_that_is_not_there_is_left_to_python(binary, tmp_path):  # noqa: F811
    store = new_vault(tmp_path / "vault", None)
    store.path.parent.rmdir()
    assert engine_saves(binary, store, decide()) == {"name": "0", "refused": "folder_missing"}
    assert not store.path.parent.exists()
    python_saves(store, decide())


#: Notes each flush: the name and the size of a file, or the name of a folder and whether a temporary file is in it.
#: `FAIL_FLUSH` makes the flush of a file or a folder fail.
FLUSHES = r"""
#define _GNU_SOURCE
#include <dirent.h>
#include <dlfcn.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
int fsync(int fd) {
    char link[64], path[4096] = "";
    struct stat seen;
    snprintf(link, sizeof link, "/proc/self/fd/%d", fd);
    if (readlink(link, path, sizeof path - 1) < 0 || fstat(fd, &seen)) return -1;
    int is_folder = S_ISDIR(seen.st_mode);
    long said = is_folder ? 0 : seen.st_size;
    if (is_folder) {
        DIR *folder = opendir(path);
        for (struct dirent *each; folder && (each = readdir(folder));) said += !strncmp(each->d_name, ".exomem-held-publish-", 21);
        if (folder) closedir(folder);
    }
    FILE *log = fopen(getenv("FLUSH_LOG"), "a");
    fprintf(log, "%s %s %ld\n", is_folder ? "folder" : "file", strrchr(path, '/') + 1, said);
    fclose(log);
    const char *fail = getenv("FAIL_FLUSH");
    if (fail && !strcmp(fail, is_folder ? "folder" : "file")) { errno = EIO; return -1; }
    return ((int (*)(int))dlsym(RTLD_NEXT, "fsync"))(fd);
}
"""


@pytest.fixture(scope="module")
def flushes(tmp_path_factory) -> dict[str, str]:
    folder = tmp_path_factory.mktemp("flushes")
    (folder / "flushes.c").write_text(FLUSHES, encoding="utf-8")
    subprocess.run(["cc", "-shared", "-fPIC", "-o", "flushes.so", "flushes.c", "-ldl"], check=True, cwd=folder)  # noqa: S607
    return {"LD_PRELOAD": str(folder / "flushes.so")}


def flushed(store: review_state.ReviewStateStore, log: Path) -> list[str]:
    """The flushes of the state's folder and the files in it, each temporary file under one name.

    Python flushes the folder twice, once by each of its two descriptors: that counts once."""
    kept: list[str] = []
    for line in log.read_text(encoding="utf-8").splitlines():
        kind, name, said = line.split()
        if held_fs.is_publish_temporary(name) or name in {store.path.name, store.path.parent.name}:
            kept.append(f"{kind} {'temporary' if held_fs.is_publish_temporary(name) else name} {said}")
    return list(dict.fromkeys(kept))


def test_the_file_is_flushed_before_its_name_and_the_folder_after(binary, tmp_path, flushes):  # noqa: F811
    """Catches a flush that is left out, one of a file that is not whole, and a rename before the flush."""
    ours, theirs = new_vault(tmp_path / "ours"), new_vault(tmp_path / "theirs")
    engine_saves(binary, ours, decide(), env={**flushes, "FLUSH_LOG": str(tmp_path / "ours.log")})
    python = python_process(theirs, [decide()], ["0"], tmp_path / "order", env={**flushes, "FLUSH_LOG": str(tmp_path / "theirs.log")}, alone=True)
    assert python.wait(30) == 0
    size = ours.path.stat().st_size
    assert flushed(ours, tmp_path / "ours.log") == [f"file temporary {size}", f"folder {ours.path.parent.name} 0"]
    assert flushed(theirs, tmp_path / "theirs.log") == [f"file temporary {size}", f"folder {theirs.path.parent.name} 0"]
    # Python flushes no folder after the first file. The engine does.
    first = new_vault(tmp_path / "first", None)
    engine_saves(binary, first, decide(), env={**flushes, "FLUSH_LOG": str(tmp_path / "first.log")})
    assert flushed(first, tmp_path / "first.log") == [f"file temporary {first.path.stat().st_size}", f"folder {first.path.parent.name} 0"]


@pytest.mark.parametrize("content", [None, OLD], ids=["first_file", "replacement"])
def test_a_failed_flush_is_never_reported_as_saved(binary, tmp_path, flushes, content):  # noqa: F811
    said = {}
    for kind in ("file", "folder"):
        store = new_vault(tmp_path / kind, content)
        said[kind] = engine_saves(binary, store, decide(), env={**flushes, "FLUSH_LOG": str(tmp_path / "log"), "FAIL_FLUSH": kind})
        assert not temporaries(store)
        found = store.path.read_bytes() if store.path.exists() else None
        assert (found == content) is (kind == "file")
    assert said == {"file": {"name": "0", "refused": "publication"}, "folder": {"name": "0", "unsettled": True}}


# --- what Python knows after the engine's save --------------------------------------------------


def test_python_s_caches_follow_the_new_file(binary, tmp_path):  # noqa: F811
    store = new_vault(tmp_path / "vault")
    vault, key = store.vault_root, f"{ITEM}:{SIGNAL}"

    def known() -> tuple[bool, Any, Any]:
        return key in store.load_shared()["records"], due_state._review_content_token(vault), dreamer_families.review_state_token(vault)

    before = known()
    assert before == known() and before[0] is False
    assert str(store.path) in review_state._SHARED and any(name == str(store.path) for name, _ in due_state._CONTENT_TOKENS)
    engine_saves(binary, store, decide())
    after = known()
    assert after[0] is True
    assert None not in after and after[1] != before[1] and after[2] != before[2]
    review_state._SHARED.clear()
    due_state._CONTENT_TOKENS.clear()
    assert known() == after


def test_the_vocabulary_index_is_current_once_python_publishes_the_mark(binary, tmp_path):  # noqa: F811
    """Catches a mark that names another file than the one replaced or the one made."""
    store = new_vault(tmp_path / "vault", None)
    vault = store.vault_root
    python_saves(store, decide(review_id=OTHER))
    bound = "INSERT INTO vocabulary_review_rows(ref, fingerprint, family, state, priority, view_json, origin_review_id, origin_fingerprint, revision) " \
            "VALUES ('exomem://a', 'b', 'c', 'pending', 0, '{}', ?, ?, 1)"

    def index(ask: Callable[[Any], Any]) -> Any:
        with contextlib.closing(deferred_index._connect(vault, create=True)) as conn, conn:
            return ask(conn)

    def is_fresh() -> bool:
        return index(lambda conn: vocabulary_review_index._fresh(conn, store.path))

    index(lambda conn: conn.execute(bound, (ITEM, SIGNAL)))
    assert is_fresh()
    for action in ("dismiss", "reopen"):
        mark = engine_saves(binary, store, decide(action))["vocabulary"]
        assert not is_fresh()
        assert tuple(mark["after"]) == vocabulary_review_index._signature(store.path)
        payload = store.load()
        vocabulary_review_index.publish_delta(
            vault, payload, before_signature=tuple(mark["before"]), after_signature=tuple(mark["after"]),
            vocabulary_refs=(), vocabulary_families=(), vocabulary_review_id=ITEM)
        assert is_fresh()
        [held] = index(lambda conn: conn.execute("SELECT origin_decision_json FROM vocabulary_review_rows").fetchone())
        assert (json.loads(held) if held else None) == payload["records"].get(f"{ITEM}:{SIGNAL}")
    first = new_vault(tmp_path / "first", None)
    mark = engine_saves(binary, first, decide())["vocabulary"]
    assert mark == {"before": None, "after": list(vocabulary_review_index._signature(first.path))}


if __name__ == "__main__":
    python_writer()
