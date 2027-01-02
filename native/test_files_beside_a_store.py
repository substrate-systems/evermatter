"""The engine keeps a file in a vault that has a configured media store, as Python does: the same rows, bytes and answer,
and the same jobs that take the file to the store.

The twins are those of `test_evidence_save_hunt.py`, with a real store: `age` encrypts, and a folder holds the copies.

Run it with the engine that ``EVERMATTER_READ_ENGINE_BINARY`` names and with `age` on the path:
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_files_beside_a_store.py``.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import test_evidence_file_saves as files  # its folder is on the path, or is that of this script
import test_evidence_save_hunt as hunt

#: The steps of this file. The owner writes the settings of the store: at once, while the next save waits for its commit, or
#: between the next upload and the save that names it.
STORE, MEANWHILE, UPLOADED = "the store's settings", "the store's settings during a save", "the store's settings after an upload"
#: The media worker's own work on one file: ``offload``, ``evict`` or ``read``.
WORK = "the media worker"
#: The process ends between the next save's commit and what follows it, and the sweep that a later process makes.
STOP, SWEEP = "a stop after the commit", "the sweep"
#: The jobs of the media ledger.
JOBS = "the media jobs"
#: How often this process was asked for room since the last such step, and from the first one on a worker is there to ask.
REQUESTS = "the requests for an eviction"
#: What a full volume of these twins has. The engine asks the real volume, so a floor is far from both.
FREE, FULL = 1 << 36, 1 << 60


# --- the child: one twin ----------------------------------------------------------------------


def child(argv: list[str]) -> int:
    """`test_evidence_file_saves.child` with the steps above."""
    from read_conformance.serve import Outcome
    from write_conformance import candidate

    from evermatter import held_uploads, media_replicas, save_route

    product, is_engine = candidate.Python.call, "--served" in argv
    waiting: list[Mapping[str, Any]] = []
    uploading: list[Mapping[str, Any]] = []

    ask, hold = save_route._ask, held_uploads.hold

    def asked(*arguments: Any) -> Any:
        while waiting:  # the state is read, and the core has not begun
            _settings(waiting.pop())
        return ask(*arguments)

    def held(*arguments: Any, **options: Any) -> Any:
        said = hold(*arguments, **options)
        while uploading:
            _settings(uploading.pop())
        return said

    save_route._ask, held_uploads.hold = asked, held
    media_replicas.start = lambda _vault: None  # it counts the copies at a time of its own, in rows that are compared

    async def call(self: Any, at: Any, step: Any, arguments: Mapping[str, Any]) -> Any:
        if step.tool == MEANWHILE:
            waiting.append(arguments) if is_engine else _settings(arguments)
            return Outcome(False, {})
        if step.tool == UPLOADED:
            uploading.append(arguments)
            return Outcome(False, {})
        if step.tool == STOP:
            if is_engine:
                _stop_after_the_next_commit()
            return Outcome(False, {})
        own = {STORE: _settings, WORK: _work, SWEEP: _sweep, JOBS: _jobs, REQUESTS: _requests}.get(step.tool)
        if own is not None:
            return Outcome(False, {"seen": await asyncio.to_thread(own, arguments)})
        outcome = await product(self, at, step, arguments)
        assert not waiting and not uploading, "nothing came between"
        return outcome

    candidate.Python.call = call
    return files.child(argv)


def _vault() -> Path:
    return Path(os.environ["EVERMATTER_VAULT_PATH"]).resolve()


def _settings(given: Mapping[str, Any]) -> None:
    """Write the store's settings as `test_media_store.selected_store` does, or take them away."""
    from evermatter import media_replicas, media_store

    vault = _vault()
    objects, config = vault.parent / "objects", vault.parent / "media.json"
    entry = None
    if given["store"] is not None:
        entry = {"store": "pier-store", "adapter": "filesystem-test", "root": str(objects), "key_version": "1", "enabled": True,
                 "eviction_enabled": True, "max_temporary_bytes": 10_000_000, "max_hydrations": 2, "minimum_idle_seconds": 0,
                 "eviction_target": 0.7, "eviction_margin": 0.1, "allowance_bytes": 10_000_000, **given["store"]}
    config.write_text(json.dumps({"vaults": {} if entry is None else {str(vault): entry}}), encoding="utf-8")
    os.environ["EVERMATTER_MEDIA_STORE_CONFIG"] = str(config)
    # Two twins stand on one volume at two times, and a refusal names its free space.
    volume = shutil.disk_usage(vault)
    shutil.disk_usage = lambda _path: type(volume)(2 * FREE, FREE, FREE)  # type: ignore[assignment]
    if entry is not None and not objects.exists():
        objects.mkdir()
        media_store.write_store_marker(objects, "pier-store")
        media_replicas.confirm_key_export(vault)


def _work(given: Mapping[str, Any]) -> Any:
    """What the worker does for a job, as `test_media_store._offload` does it."""
    from evermatter import media_bindings, media_jobs, media_store
    from evermatter.governance.principal import library_scope

    vault = _vault()
    path = vault / given["path"]
    with library_scope():
        assert media_bindings.recover(vault, sweep=True), "the worker's own view of the vault is behind"
        if given["does"] == "read":
            is_there = path.exists()
            with media_store.open_original(vault, path) as original:
                return {"was_local": is_there, "bytes": original.stream.read().hex()}
        if given["does"] == "evict":
            return {"evicted": media_store.evict(vault, path), "is_local": path.exists()}
        ledger = media_jobs.MediaJobStore(vault)
        queued = ledger.get_by_binary(path, media_type=media_jobs.OFFLOAD_MEDIA_TYPE)
        claimed = ledger.claim_next() if queued is not None else None
        assert claimed is None or claimed.binary_path == path, claimed
        reference = media_store.offload(vault, path)
        if claimed is not None:
            ledger.complete_offload(claimed)
            ledger.complete(claimed)
        return {"was_queued": claimed is not None, "is_stored": reference is not None}


def _sweep(_given: Mapping[str, Any]) -> None:
    from evermatter import media_store
    from evermatter.governance.principal import library_scope

    with library_scope():
        media_store.enqueue_offloads(_vault())


def _jobs(_given: Mapping[str, Any]) -> list[Any]:
    from evermatter import media_jobs

    path = media_jobs.job_store_path(_vault())
    if not path.exists():
        return []
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as ledger:
        return [list(row) for row in ledger.execute("SELECT binary_rel, media_type, do_offload, state FROM jobs ORDER BY id")]


def _requests(_given: Mapping[str, Any]) -> list[int]:
    from evermatter import disk_report, media_worker

    disk_report.refusal_facts = lambda _vault: disk_report.RefusalFacts(None, None, FULL * 2, worker_present=True)  # type: ignore[assignment]
    asked = [request.free_target - FULL for request in media_worker._EVICTION_REQUESTS.values()]
    media_worker._EVICTION_REQUESTS.clear()
    return asked


def _stop_after_the_next_commit() -> None:
    """The next save of a file is committed, and nothing of what follows it is done."""
    from evermatter import save_route, save_state_files

    hold = save_route._FILED["save_evidence"]

    @contextmanager
    def held(*arguments: Any) -> Any:
        save_route._FILED["save_evidence"] = hold
        with hold(*arguments) as filed:
            yield filed._replace(follow=save_state_files._nothing)

    save_route._FILED["save_evidence"] = held


if __name__ == "__main__":
    raise SystemExit(child(sys.argv[1:]))

import pytest  # noqa: E402
from test_file_batches import uncounted  # noqa: E402
from write_conformance import served  # noqa: E402
from write_conformance.cases_source_files import _JPEG  # noqa: E402
from write_conformance.sources import START  # noqa: E402

from evermatter import (  # noqa: E402
    client_artifacts,
    media_capacity,
    media_store,
    original_pool,
    originals,
    save_route,
    save_state_evidence,
    save_state_files,
)

pytestmark = pytest.mark.timeout(900)
needs_twins = pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")

vault, twins = hunt.vault, hunt.twins
bytes_that_are_no_pickle = hunt.bytes_that_are_no_pickle  # used by each test: one random secret in 256 needs it


@pytest.fixture(autouse=True)
def own_child(monkeypatch: pytest.MonkeyPatch) -> None:
    """The twins run this file, whose steps know the store."""
    monkeypatch.setattr(hunt, "__file__", __file__)


@pytest.fixture
def key(tmp_path: Path) -> dict[str, str]:
    """The keys of a store. A run that has an engine and no `age` fails here, and skips nothing."""
    identity, names = tmp_path / "identity", tmp_path / "name-key"
    subprocess.run(["age-keygen", "-o", str(identity)], check=True, capture_output=True)  # noqa: S603, S607
    said = subprocess.run(["age-keygen", "-y", str(identity)], check=True, capture_output=True, text=True)  # noqa: S603, S607
    names.write_bytes(b"k" * 32)
    return {"recipient": said.stdout.strip(), "identity_path": str(identity), "name_key_path": str(names)}


def _settings_step(key: Mapping[str, str] | None, *, tool: str = STORE, **more: Any) -> dict[str, Any]:
    return {"tool": tool, "arguments": {"store": None if key is None else {**key, **more}}}


def _worker(does: str, path: str) -> dict[str, Any]:
    return {"tool": WORK, "arguments": {"does": does, "path": path}}


def _own(tool: str) -> dict[str, Any]:
    return {"tool": tool, "arguments": {}}


FOLDER = "Evidence/Harbor watch/Lamp logs"
SAVES = ("save_evidence", "save_source")


def _source(title: str, name: str, content: bytes, **more: Any) -> dict[str, Any]:
    held = files._save(name, content, title, **more)["arguments"]["held"]
    return {"tool": "save_source", "arguments": {"title": title, "source_kind": "app-note", "held": held}}


def _filed(title: str, suffix: str) -> str:
    return f"Sources/App notes/{START.date()}-{title}{suffix}"


def _by(found: Any) -> list[str]:
    """Who made each save: the engine, or Python for the reason that the engine gave."""
    return [step.python_made or "engine" for step in found.run.steps if step.tool in SAVES]


def _seen(found: Any, tool: str) -> list[Any]:
    """What both twins saw in the steps of this ``tool``, which is the same."""
    python, engine = ([step["reply"]["seen"] for step in twin["steps"] if step["tool"] == tool] for twin in (found.python, found.engine))
    assert engine == python
    return engine


def _differences(found: Any) -> list[str]:
    """`Twins.differences` without the worker's own steps and without the owner's: each copy in a store has
    a random name and key, and settings that change during the save of one twin change before that of the other."""
    own = {f"step {number}," for number, step in enumerate(found.engine["steps"]) if step["tool"] in (WORK, STORE, MEANWHILE)}
    return [line for line in found.differences() if not any(line.startswith(name) for name in own)]


def _listed_late(found: Any, number: int, page: str) -> set[str]:
    """What differs in step ``number`` because the due list read the new ``page`` at another time, with a store or without.

    The media pass writes the page of a Source again when its text is to be read. Python lists the page before that pass; after
    a save of the engine the store thread lists it once the reply is out, and so finds the later size. No other field may differ."""
    rows = []
    for twin in (found.python, found.engine):
        [row] = [values for address, values in twin["steps"][number]["changed"].items()
                 if address.sink == "state:.artifact-role-state.sqlite" and tuple(address.key) == ("pages", page)]
        rows.append({name: value for name, value in json.loads(row[-1]).items() if name != "generation"})
    assert rows[0] == rows[1]
    late = (f"step {number}, made by the engine: state.bytes.audit:value .due-state-covered.json",
            f"step {number}, made by the engine: state.bytes.categories.unprocessed_source.{page}.open.0.fingerprint:value",
            f"step {number}, made by the engine: state:.artifact-role-state.sqlite/rows.payload:value pages|{page}:")
    return {line for line in found.differences() if line.startswith(late)}


def _offloads(jobs: list[Any]) -> Counter[str]:
    return Counter(path for path, _kind, is_offload, _state in jobs if is_offload)


# --- the same rows, bytes, answer and jobs ----------------------------------------------------


@needs_twins
@pytest.mark.parametrize("layout", hunt.LAYOUTS)
def test_the_engine_keeps_an_original_beside_a_store_as_python_does(twins: Any, key: dict[str, str], layout: str) -> None:
    """Each kind of file that the engine keeps, and a text. The jobs are rows of the ledger, which the twins compare."""
    found = twins(layout, [
        _settings_step(key),
        files._save("wick order.csv", b"wicks,day\n40,2\n12,3\n", title="Order of wicks", description="Counted by the door."),
        files._save("bell record.txt", b"Rung twice\r\nat two\n", content_type="text/plain"),
        files._save("lamp plan.yaml", b"wick: long\nbell: old\n", content_type=None),
        files._save("rope tension.dat", bytes(range(256)), content_type="application/octet-stream"),
        hunt._save("tide letter.txt", "The tide was late.\n", title="Letter of the tide", description="Read at noon."),
        _own(JOBS),
        _source("Winch parts", "winch.csv", b"winch,anchor\n4,9\n"),
        _source("Fog hours", "fog.txt", b"Nine hours of fog\n", content_type="text/plain"),
        {"tool": "save_source", "arguments": {"title": "Pier talk", "source_kind": "app-note", "content": "The pier is wet.\n"}},
        _own(JOBS), _own(SWEEP), _own(JOBS), files.TREE,
    ])
    inner, fog = hunt.LAYOUTS[layout], 8
    assert set(_differences(found)) <= _listed_late(found, fog, f"{inner}{_filed('fog-hours', '.txt.md')}")
    assert _by(found) == ["engine"] * 8, "the engine made each save, and Python none"
    evidence, _sources, swept = _seen(found, JOBS)
    assert f"{inner}{FOLDER}/tide letter.txt" in _offloads(evidence), "a text that is kept as a file goes to the store at once"
    assert f"{inner}{FOLDER}/rope tension.dat" in _offloads(evidence)
    assert max(_offloads(swept).values()) == 1, "a job that is there already comes no second time"
    audit = found.engine["audit"]
    assert (audit["state"], audit["saves_unread"]) == ("checked_pages_equal", {}), audit


@needs_twins
def test_each_original_of_a_call_of_several_goes_to_the_store(twins: Any, key: dict[str, str]) -> None:
    """Catches a call of several files that queues the copy of one of them, or of none."""
    batch = files._save("rope.dat", b"\x01rope 7", content_type="application/octet-stream")
    second = files._save("bell.csv", b"bell,rung\nold,2\n")["arguments"]["held"]
    photo = files._save("pier.jpg", _JPEG, content_type="image/jpeg")["arguments"]["held"]
    batch["arguments"]["held"] = [{**batch["arguments"]["held"], "previews": True}, second, photo]
    found = twins("root", [_settings_step(key), batch, _own(JOBS), _own(SWEEP), _own(JOBS), files.TREE])
    assert uncounted(_differences(found)) == []
    assert _by(found) == ["engine"]
    at_once, swept = _seen(found, JOBS)
    # A table that recall reads as data stays on the machine (`originals.original_state`).
    assert _offloads(at_once) == _offloads(swept) == {f"{FOLDER}/{name}": 1 for name in ("rope.dat", "pier.jpg")}


@needs_twins
def test_the_name_and_the_bytes_of_an_evicted_original_are_taken(twins: Any, key: dict[str, str]) -> None:
    """The bytes are gone from the folder. Its page still has the name, and the store still has the bytes."""
    first, second = _filed("pier-parts", ".csv"), _filed("pier-parts-2", ".csv")
    log = f"{FOLDER}/rope.dat"
    found = twins("root", [
        _settings_step(key),
        _source("Pier parts", "parts.csv", b"rope,anchor\n7,1\n"), _own(SWEEP), _worker("offload", first), _worker("evict", first),
        _source("Pier parts", "parts.csv", b"rope,anchor\n8,1\n"), _source("Pier parts", "parts.csv", b"rope,anchor\n9,1\n"),
        _source("Pier list", "list.csv", b"rope,anchor\n7,1\n"),  # the evicted bytes again
        files._save("rope.dat", b"\x01rope 7"), _own(SWEEP), _worker("offload", log), _worker("evict", log),
        files._save("rope.dat", b"\x01rope 8"), files._save("other.dat", b"\x01rope 7"), files.TREE,
    ])
    assert _differences(found) == []
    evicted = [seen for seen in _seen(found, WORK) if "evicted" in seen]
    assert evicted == [{"evicted": True, "is_local": False}] * 2
    assert _by(found) == ["engine", "engine", "engine", "args_unported", "engine", "page_unported", "args_unported"]
    paths = [step["reply"]["files"][0].get("path") for step in found.engine["steps"] if step["tool"] == "save_source"]
    assert paths[:3] == [first, second, _filed("pier-parts-3", ".csv")]


@needs_twins
def test_a_save_meets_the_hard_floor_alone(twins: Any, key: dict[str, str]) -> None:
    """The upload floor is for a file that comes back from the store. Below the hard one Python refuses, and its refusal
    asks for the eviction."""
    between: dict[str, Any] = {"upload_floor_bytes": FULL, "small_save_floor_bytes": 0}
    below = {**between, "small_save_floor_bytes": FULL}
    filled = _settings_step(key, tool=UPLOADED, **below)  # an upload is refused too, before a save could name it
    found = twins("root", [
        _settings_step(key, **between),
        files._save("between.csv", b"wicks,day\n1,2\n"), _source("Between floors", "between.csv", b"wicks,day\n2,2\n"),
        hunt._save("between.txt", "Between the floors.\n"), _own(REQUESTS),
        filled, files._save("below.csv", b"wicks,day\n3,2\n"), _own(REQUESTS),
        _settings_step(key, **between), filled, _source("Below floors", "below.csv", b"wicks,day\n4,2\n"), _own(REQUESTS),
        hunt._save("below.txt", "Below both floors.\n"), _own(REQUESTS),
        _settings_step(key, upload_floor_bytes=0, small_save_floor_bytes=FULL),  # the lesser one holds
        files._save("above.csv", b"wicks,day\n5,2\n"), files.TREE,
    ])
    assert _differences(found) == []
    assert _by(found) == ["engine"] * 3 + ["vault_layout"] * 3 + ["engine"]
    refused = [str(step["reply"]) for step in found.engine["steps"] if step["tool"] in SAVES][3:6]
    assert all(media_capacity.UPLOAD_SPACE_BUSY in reply for reply in refused), refused
    first, *asked = _seen(found, REQUESTS)
    assert (first, [len(targets) for targets in asked]) == ([], [1, 1, 1]), "each refusal wakes the worker once"


@needs_twins
@pytest.mark.parametrize("name", ["added", "changed", "removed"])
def test_a_store_that_changes_while_the_save_waits(twins: Any, key: dict[str, str], name: str) -> None:
    """The save is the same with a store and without one. What follows it reads the settings that stand then."""
    before, after = {
        "added": (_settings_step(None), _settings_step(key, tool=MEANWHILE)),
        "changed": (_settings_step(key), _settings_step(key, tool=MEANWHILE, max_object_bytes=1)),
        "removed": (_settings_step(key), _settings_step(None, tool=MEANWHILE)),
    }[name]
    saves = [
        files._save("rope.dat", b"\x02rope 1"), hunt._save("rope letter.txt", "The rope is worn.\n"),
        _source("Rope count", "rope.csv", b"rope,anchor\n1,1\n"),
    ]
    made = _settings_step(key)  # the first step with a store confirms its key, which writes rows
    found = twins("root", [made, *(step for save in saves for step in (before, after, save)), _own(JOBS), files.TREE])
    assert _differences(found) == []
    assert _by(found) == ["engine"] * 3
    [jobs] = _seen(found, JOBS)
    assert sorted(_offloads(jobs)) == ([f"{FOLDER}/rope letter.txt", f"{FOLDER}/rope.dat"] if name == "added" else [])


@needs_twins
def test_what_the_engine_saved_goes_to_the_store_and_comes_back(twins: Any, key: dict[str, str]) -> None:
    contents = {f"{FOLDER}/rope.dat": b"\x03rope 1", f"{FOLDER}/rope letter.txt": b"The rope is worn.\n"}
    work = [_worker(does, path) for path in contents for does in ("offload", "evict", "read")]
    found = twins("root", [
        _settings_step(key), files._save("rope.dat", contents[f"{FOLDER}/rope.dat"]),
        hunt._save("rope letter.txt", contents[f"{FOLDER}/rope letter.txt"].decode()), _own(JOBS), *work, _own(JOBS), files.TREE,
    ])
    assert _differences(found) == []
    assert _by(found) == ["engine"] * 2
    assert _seen(found, WORK) == [
        said for content in contents.values()
        for said in ({"was_queued": True, "is_stored": True}, {"evicted": True, "is_local": False}, {"was_local": False, "bytes": content.hex()})]
    audit = found.engine["audit"]
    assert (audit["state"], audit["saves_unread"]) == ("checked_pages_equal", {}), audit
    assert audit["examples"] == [], audit


@needs_twins
def test_the_sweep_finds_a_file_whose_process_ended_after_the_commit(twins: Any, key: dict[str, str]) -> None:
    found = twins("root", [
        _settings_step(key), _own(STOP), files._save("rope.dat", b"\x04rope 1"), _own(JOBS), _own(SWEEP), _own(JOBS), files.TREE,
    ])
    assert _by(found) == ["engine"]
    lost, swept = ([step["reply"]["seen"] for step in twin["steps"] if step["tool"] == JOBS] for twin in (found.engine, found.python))
    assert lost[0] == [], "the engine's process ended before the job"
    assert lost[1] == swept[1] == swept[0] == [[f"{FOLDER}/rope.dat", "binary", 1, "pending"]]


# --- the parts --------------------------------------------------------------------------------


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(files.held_uploads, "caller_bindings", lambda _who: ("an invented caller",))
    place = tmp_path / "vault"
    place.mkdir()
    return place


@pytest.fixture
def configure(root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    def write(**more: Any) -> None:
        entry = {"store": "pier-store", "adapter": "filesystem-test", "root": str(tmp_path / "objects"), "key_version": "1",
                 "recipient": "nobody", "identity_path": "none", "name_key_path": "none", "enabled": True, **more}
        config = tmp_path / "media.json"
        config.write_text(json.dumps({"vaults": {str(root.resolve()): entry}}), encoding="utf-8")
        monkeypatch.setenv("EVERMATTER_MEDIA_STORE_CONFIG", str(config))

    return write


def test_a_store_leaves_an_original_a_plain_file_and_a_pool_does_not(
    root: Path, configure: Callable[..., None], monkeypatch: pytest.MonkeyPatch,
) -> None:
    configure()
    assert originals.configuration(root) is not None
    assert save_state_evidence.state(root)["is_sound"] is True
    monkeypatch.setattr(original_pool, "enabled", lambda _root: True)
    assert save_state_evidence.state(root)["is_sound"] is False


@pytest.mark.parametrize(("upload", "hard", "stated"), [(900, 200, 200), (100, 200, 100), (None, 200, 200), (900, 0, 0)])
def test_the_stated_floor_is_the_one_that_a_save_meets(
    root: Path, configure: Callable[..., None], upload: int | None, hard: int, stated: int,
) -> None:
    """And a floor that moves is read again."""
    configure()
    before = save_state_evidence.marks(root)
    configure(small_save_floor_bytes=hard, **({} if upload is None else {"upload_floor_bytes": upload}))
    assert save_state_evidence.marks(root) != before
    assert save_state_evidence.state(root)["floor"] == stated
    with media_capacity.upload_room(root) as room:
        assert room is not None
        assert room.floor_for(1 << 30) == stated


def test_a_store_that_cannot_be_reached_fails_no_save_of_a_text(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The text is in the vault. A caller that hears of a failure here would send it again."""
    terminal = {"warnings_count": 0, "leaf_result": {"path": f"{FOLDER}/rope letter.txt", "warnings": []}}
    asked: list[Path] = []

    def enqueue(_root: Path, path: Path) -> int:
        asked.append(path)
        raise RuntimeError("an invented fault")

    monkeypatch.setattr(media_store, "enqueue_offload", enqueue)
    monkeypatch.setattr(save_route, "_save", lambda *_arguments, **_options: terminal)
    monkeypatch.setattr(save_route, "is_on", lambda command: command == "save_evidence")
    monkeypatch.setattr(save_route, "not_ready", dict)
    monkeypatch.setattr(save_route.public_surface, "spelled", lambda _command, arguments: ("save_evidence", arguments))
    command = type("Command", (), {"name": "preserve_evidence", "leaf": staticmethod(lambda *_arguments, **_options: pytest.fail("Python saved again"))})
    given = {"scope": "Harbor watch", "category": "Lamp logs", "name": "rope letter.txt", "text": "The rope is worn.\n"}
    assert save_route.run(None, command, (root,), given, key=None, public_key=None) == (terminal["leaf_result"], terminal)  # type: ignore[arg-type]
    assert asked == [root / FOLDER / "rope letter.txt"]


def test_a_store_that_cannot_be_reached_stops_no_later_step(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    said: list[str] = []

    def enqueue(_root: Path, path: Path) -> int:
        said.append(f"offload {path.relative_to(root)}")
        raise RuntimeError("an invented fault")

    monkeypatch.setattr(media_store, "enqueue_offload", enqueue)
    monkeypatch.setattr(client_artifacts, "_schedule_media", lambda *_arguments, **_options: said.append("media"))
    monkeypatch.setattr(client_artifacts, "_name_tables", lambda *_arguments: said.append("tables"))
    file = files._upload(root)
    path = f"{FOLDER}/winch-list.csv"
    row = {"file_id": file["file_id"], "outcome": "stored", "stored_path": path, "path": path, "warnings": []}
    terminal = {"warnings_count": 0, "leaf_result": {"files": [row], "summary": {"stored": 1, "already_stored": 0, "failed": 0}}}
    with save_state_files.hold_evidence(None, root, files._call(file)) as filed:  # type: ignore[arg-type]
        filed.follow(terminal)
    assert said == [f"offload {path}", "media", "tables"], "the job of the store comes before that of a reader, as Python makes them"
    assert not files._is_held(root, file)
