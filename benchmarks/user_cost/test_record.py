"""The recorder over a real service: the shipped manager, worker, door and engine on a small vault in store mode.

``PYTHONPATH=src:benchmarks:native:tests python -m pytest -p conftest benchmarks/user_cost/test_record.py``

`Mix` stands in for the arm of that name, and `lay_out` for `stores.lay_out`. `test_replay` uses both, with the one
recording that `recorded` makes.
"""

from __future__ import annotations

import atexit
import functools
import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from collections import Counter
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import record_fixtures
from read_door_service import result_of
from test_read_door_service import created, store_mode_service
from user_cost import record

from evermatter import save_route

pytestmark = pytest.mark.timeout(600, method="signal")

ENGINE = "EVERMATTER_READ_ENGINE_BINARY"
MIX = {**{f"EVERMATTER_READ_DOOR_{command}": "on"
          for command in ("READ_MEMORY", "RECORD_MEMORY", "ASK_MEMORY", "ACTIVATE_CONTEXT")},
       "EVERMATTER_SAVE_CORE_ADD_OBSERVATION": "on"}
LEDGER = "Publications ledger"
JIG, GAUGE = "Dovetail jig", "Marking gauge"
#: A page names this person, so a recall about them asks Python what is due.
PERSON = "Orrin Vale"
PLACE = "live"


def engine() -> Path:
    if ENGINE not in os.environ:
        pytest.skip(f"{ENGINE} names no engine")
    return Path(os.environ[ENGINE]).absolute()


def lay_out(folder: Path, mode: str, place: str) -> Path:
    """A fresh copy of the built vault at its one place. The folder that lies there is put aside."""
    live = Path(folder) / PLACE / place
    if live.exists():
        shutil.rmtree(live)
    shutil.copytree(Path(folder) / mode / "root", live, symlinks=True)
    return live


class Mix:
    """The arm `mix`: today's service with each ported command on."""

    name = "mix"

    def __init__(self, service: Any, root: Path, hook: Any) -> None:
        self.service, self.root = service, root
        hook(next(service.python.parents[1].glob("lib/python*/site-packages")))

    def start(self, _box: Any) -> None:
        self.service.start(**MIX)
        self.service.settings = MIX
        self.service.wait_for_door()
        self.service.owner = self.service.token()
        # The worker builds what a recall reads after its start.
        self.service.until(lambda: self.ask({"tool": "recall_context", "arguments": {"turn": "gannet"}})["by"] == "rust", 120)

    def processes(self) -> dict[str, int]:
        pids = {role: self.service.pid(role) for role in ("worker", "door", "engine")}
        return {"launcher": self.service.process.pid, **pids}

    def _saves(self) -> Counter[str]:
        return Counter({said.get("reason", "core"): entry["value"] for entry in self.service.get("/metrics.json").json()["counters"]
                        if entry["name"] == save_route.SAVES_METRIC and (said := entry["labels"])})

    def ask(self, request: dict[str, Any]) -> dict[str, Any]:
        is_save = request.get("kind") == "observation"
        before = self._saves() if is_save else Counter()
        response, way = self.service.through(
            lambda: self.service.post_mcp(request["tool"], request["arguments"], self.service.owner))
        if is_save:
            way = "+".join(self._saves() - before)
        reply = result_of(response)["structuredContent"]
        by = "rust" if way in ("served", "core") else "python"
        return {"status": "ok", "by": by, "why": None if by == "rust" else way or "not_ported", "reply": reply}

    def stop(self) -> None:
        self.service.stop()


def request(kind: str, tool: str, **arguments: Any) -> dict[str, Any]:
    return {"phase": "hour", "kind": kind, "tool": tool, "arguments": arguments, "at_ms": 0, "caller": 0}


def observed(page: str, text: str) -> dict[str, Any]:
    return request("observation", "add_observation", note=page, category="finding", text=text,
                   unlinked_reason="An invented remark stands alone.")


def small_plan(jig: str, gauge: str) -> list[dict[str, Any]]:
    """One request of each kind, two saves in a row, and reads before and after what Python writes."""
    return [
        request("page_read", "read_page", page=jig),
        request("page_read", "read_page", page=GAUGE),
        request("page_read", "read_page", page="A name that nothing holds"),
        request("records_query", "query_records", collection=LEDGER),
        request("search", "search_memory", query="pin board"),
        request("recall", "recall_context", turn="How do I use the dovetail jig?"),
        request("recall", "recall_context", turn=f"What do I know about {PERSON}?"),
        observed(jig, "Wax the runners each spring"),
        observed(gauge, "Lock the thumb screw"),
        request("page_read", "read_page", page=gauge),
        request("note", "create_note", title="Tenon saw", type="insight", unlinked_reason="standalone",
                content="# Tenon saw\n\n## Observations\n\n- [use] Cut the cheeks first\n"),
        request("search", "search_memory", query="cheeks"),
    ]


class Made:
    """A built vault, and a recording of a plan on it."""

    def __init__(self, plan: Any = small_plan, *, more: Any = None, quiet: float = 1.0) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="user-cost-"))
        atexit.register(shutil.rmtree, self.folder, ignore_errors=True)
        root = self.folder / PLACE / record.PLACE
        root.mkdir(parents=True)
        with store_mode_service(root, engine()) as service:
            pages = self._built(service, more)
            shutil.copytree(root, self.folder / "store" / "root", symlinks=True)
            self.plan = self.folder / "plan.jsonl"
            self.requests = [{"n": n, **one} for n, one in enumerate(plan(*pages), 1)]
            self.plan.write_text("".join(json.dumps(one) + "\n" for one in self.requests), encoding="utf-8")
            self.out = self.folder / "runs" / "recording"
            self.out.parent.mkdir()
            self.about = record.record(lambda at, hook: Mix(service, at, hook), self.folder, self.plan, self.out, engine(),
                                       quiet=quiet, lay_out=lay_out)

    @staticmethod
    def _built(service: Any, more: Any) -> list[str]:
        service.running(**MIX)
        service.owner = service.token()
        service.mcp("manage_memory", {"operation": "connections.create_entity", "arguments": {
            "entity_type": "person", "name": PERSON, "summary": "An invented joiner."}}, service.owner)
        pages = [created(service, JIG, f"[[{PERSON}]] clamps the pin board before the first cut #joinery")["path"],
                 created(service, GAUGE, f"Set it to the stock as in [[{JIG}]] #joinery")["path"]]
        service.mcp("manage_memory", {"operation": "records.create", "arguments": {
            "manifest_path": record_fixtures.LEDGER_COLLECTION_PATH, "scaffold": True,
            "manifest_text": record_fixtures.LEDGER_MANIFEST_TEXT.replace("strategy: markdown-items", "strategy: sqlite"),
            "why": "Track published entries"}}, service.owner)
        for day in range(1, 4):
            item = record_fixtures.ledger_item(published_on=f"2026-09-0{day}", slug=f"note-{day}", word_count=day * 10)
            service.until(lambda item=item: "error" not in service.mcp(
                "add_record", {"collection": LEDGER, "item": item, "why": "Log an entry"}, service.owner), 60)
        if more is not None:
            more(service)
        time.sleep(1)
        service.stop()
        return pages

    def lines(self, name: str) -> list[dict[str, Any]]:
        return list(record.lines(self.out / name))


@functools.cache
def recorded() -> Made:
    """The one recording of this run of the tests."""
    return Made()


@pytest.fixture
def made() -> Made:
    # The test runner may load this file under a second name, and one recording is enough for both.
    from user_cost import test_record

    return test_record.recorded()


# -- a recording of a real service --------------------------------------------------------------------------------------


def test_each_frame_of_both_processes_is_there_in_the_order_of_sending(made):
    frames = made.lines(record.FRAMES)
    assert [line["t"] for line in frames] == sorted(line["t"] for line in frames)
    assert {line["process"] for line in frames} >= {"door", "worker"}
    of: dict[int, list[dict[str, Any]]] = {}
    for line in frames:
        if line["n"] is None:
            assert not any(one["begin"] <= line["t"] <= one["end"] for one in made.lines(record.REQUESTS)
                           if line["frame"]["op"] in record.ASKED and not line["frame"].get("rehearsal"))
        else:
            of.setdefault(line["n"], []).append(line)
    assert {line["frame"]["op"] for line in frames if line["n"] is None} >= {"grant", "read", "recall"}
    asked = made.lines(record.REQUESTS)
    assert [one["n"] for one in asked] == [one["n"] for one in made.requests]
    for one in asked:
        found = of.get(one["n"], [])
        assert [line["part"] for line in found] == [[nth, len(found)] for nth in range(1, len(found) + 1)]
        assert all(one["begin"] <= line["t"] <= line["done"] <= one["end"] for line in found), one
        if one["by"] == "rust":
            assert found[-1]["reply"]["status"] in ("served", "saved")
        else:
            assert one["why"], one
    assert {one["kind"] for one in asked if one["by"] == "rust"} >= {"page_read", "records_query", "search", "recall", "observation"}


def test_the_questions_of_the_engine_stand_beside_the_frame_with_their_answers(made):
    told = [(line, one) for line in made.lines(record.FRAMES) if line["n"] is not None for one in line["answers"]]
    assert {(line["frame"]["op"], one["ask"]) for line, one in told} >= {("recall", "due_rows"), ("save", "confirm")}
    for _line, one in told:
        assert one["about"] and one["answer"], one


def test_a_save_has_the_store_as_it_was_right_before_and_right_after(made, tmp_path):
    saves = [line for line in made.lines(record.FRAMES) if (line["reply"] or {}).get("status") == "saved"]
    assert len(saves) == made.about["saves_kept"] == 2
    for line in saves:
        def audited(part: str, line: dict[str, Any] = line) -> int:
            file = record.unfold(made.out / record.BLOBS, line[part]["collections.sqlite"], tmp_path / "store.sqlite")
            with closing(sqlite3.connect(f"{file.as_uri()}?immutable=1", uri=True)) as link:
                return link.execute("SELECT count(*) FROM store_audit").fetchone()[0]

        assert audited("left") > audited("store") > 0


def test_the_manifest_says_that_a_recording_ran_and_holds_the_hash_of_each_file(made, tmp_path):
    began, ended = record.lines(made.out.parent / record.MANIFEST)
    assert (began["state"], ended["state"]) == ("began", "ended")
    assert {began["arm"], ended["arm"]} == {"recording"}
    assert ended["valid"] and ended["why_not"] == [] and ended["switches_same_at_end"]
    assert ended["files"] == {path.name: record.sha256(path) for path in made.out.iterdir() if path.is_file()}
    assert {record.RECORDING, record.FRAMES, record.REQUESTS, record.STATES} == set(ended["files"])
    assert ended["engine_sha256"] == record.sha256(engine()) and ended["plan_sha256"] == record.sha256(made.plan)
    assert ended["switches"]["door"]["EVERMATTER_READ_DOOR_READ_MEMORY"] == "on"
    assert all(name.startswith(record.SHOWN) for shown in ended["switches"].values() for name in shown)
    assert (made.about["source"], made.about["place"]) == (str(made.folder), record.PLACE)
    blobs, states = made.out / record.BLOBS, made.lines(record.STATES)
    kept = {blob for state in states for blob in state["store"].values() if blob}
    kept |= {blob for line in made.lines(record.FRAMES) for part in ("store", "left") for blob in (line.get(part) or {}).values()}
    for blob in blobs.iterdir():
        if blob.name in kept:
            blob = record.unfold(blobs, blob.name, tmp_path / blob.name)
        assert blob.name in (record.PAGES, record.sha256(blob))


# -- the parts, without a service ---------------------------------------------------------------------------------------


def raw(folder: Path, pid: int, *sent: tuple[int, int, int | None, str]) -> None:
    """What the recorder of one process leaves: the times of each frame, its request, and its text."""
    (folder / record.BLOBS).mkdir(exist_ok=True)
    text = "".join(f'{{"n":{json.dumps(n)},"t":{t},"process":"door","pid":{pid},"frame":{frame},'
                   f'"answers":[],"reply":null,"done":{done}}}\n' for t, done, n, frame in sent)
    (folder / f"raw-{pid}.jsonl").write_text(text, encoding="utf-8")


def test_frames_of_two_processes_come_in_the_order_of_sending_as_the_bytes_that_were_sent(tmp_path):
    first = '{"id":7,"op":"read","z":1e-07,"a":[1.0,-0.0,12345678901234567890],"text":"Hobel\u2028\\n"}'
    raw(tmp_path, 11, (10, 40, 1, first), (90, 95, 1, '{"id":9,"op":"read"}'))
    raw(tmp_path, 12, (5, 8, None, '{"id":1,"op":"status"}'), (30, 35, 1, '{"id":2,"op":"read"}'))
    assert record.gather(tmp_path) == {"frames": 4, "beside": 1}
    found = list(record.lines(tmp_path / record.FRAMES))
    assert [(line["t"], line["pid"], line.get("part"), line.get("beside")) for line in found] == [
        (5, 12, None, None), (10, 11, [1, 3], False), (30, 12, [2, 3], True), (90, 11, [3, 3], False)]
    assert f'"frame":{first},'.encode() in (tmp_path / record.FRAMES).read_bytes()
    assert not list(tmp_path.glob("raw-*"))


def test_a_frame_that_would_come_back_otherwise_is_no_recording(tmp_path):
    raw(tmp_path, 11, (10, 40, 1, '{"id":7,"op":"read","budget":1.50}'))
    with pytest.raises(ValueError, match="does not come back as it was sent"):
        record.gather(tmp_path)


def test_a_folder_that_exists_is_an_error_and_stays_as_it_is(tmp_path):
    out = tmp_path / "runs" / "one"
    out.mkdir(parents=True)
    (out / "kept").write_text("An older run")
    with pytest.raises(FileExistsError):
        record.record(lambda *_: pytest.fail("the arm was made"), tmp_path, tmp_path / "plan.jsonl", out, tmp_path / "engine")
    assert [path.name for path in out.parent.iterdir()] == ["one"] and (out / "kept").read_text() == "An older run"


class Silent:
    """An arm whose release does not hold the recorder, so nothing writes a frame down."""

    def start(self, _box: Any) -> None: ...

    def processes(self) -> dict[str, int]:
        return {"worker": os.getpid()}

    def stop(self) -> None: ...


def test_an_arm_that_does_not_record_is_an_error_and_the_manifest_says_why(tmp_path):
    for name in ("plan.jsonl", "engine"):
        (tmp_path / name).write_text("")
    with pytest.raises(RuntimeError, match="the recorder is not in its release"):
        record.record(lambda *_: Silent(), tmp_path, tmp_path / "plan.jsonl", tmp_path / "runs" / "one", tmp_path / "engine",
                      lay_out=lambda *_: tmp_path)
    began, ended = record.lines(tmp_path / "runs" / record.MANIFEST)
    assert began["state"] == "began" and (ended["state"], ended["valid"]) == ("ended", False)
    assert "the recorder is not in its release" in ended["why_not"][0]


def test_a_state_says_what_changed_and_a_receipt_alone_makes_none(tmp_path):
    out, vault, store = tmp_path / "out", tmp_path / "vault", tmp_path / "store"
    for folder in (out / record.BLOBS, vault / "_Governance" / "events", store):
        folder.mkdir(parents=True)
    page, names = vault / "Bench plane.md", frozenset({"main.sqlite", "side.sqlite"})
    page.write_text("Set the iron")
    with closing(sqlite3.connect(store / "main.sqlite")) as link:
        link.execute("PRAGMA journal_mode = WAL")
        link.execute("CREATE TABLE planes(name)")
        states = record.States(out, vault, store, 0.1)
        assert states.take(names) == states.take(names) == 0
        (vault / "_Governance" / "events" / "one.json").write_text("{}")
        assert states.take(names) == 0 and not states.moved(names)
        link.execute("INSERT INTO planes VALUES ('Jointer')")  # it stands in the log only, not in the main file
        link.commit()
        assert states.moved(names) and states.take(names) == 1
        page.unlink()
        assert states.take(names) == 2
    first, second, third = record.lines(out / record.STATES)
    assert set(first["store"]) == {"main.sqlite"} and set(first["vault"]) == {"Bench plane.md"}
    assert first["vault"]["Bench plane.md"] == hashlib.sha256(b"Set the iron").hexdigest()
    assert third["vault"] == {"Bench plane.md": None} and third["store"] == {}
    file = record.unfold(out / record.BLOBS, second["store"]["main.sqlite"], tmp_path / "second.sqlite")
    with closing(sqlite3.connect(file)) as link:
        assert link.execute("SELECT name FROM planes").fetchall() == [("Jointer",)]


def test_two_states_of_a_store_share_their_pages_and_both_come_back_byte_for_byte(tmp_path):
    folder, source = tmp_path / record.BLOBS, tmp_path / "main.sqlite"
    folder.mkdir()
    blobs, kept = record.Blobs(folder), []
    with closing(sqlite3.connect(source)) as link:
        link.execute("PRAGMA journal_mode = WAL")
        link.execute("CREATE TABLE planes(id INTEGER PRIMARY KEY, name)")
        link.execute("CREATE INDEX by_name ON planes(name)")  # a backup into a new file would give it the number 1
        link.executemany("INSERT INTO planes(name) VALUES (?)", [(f"Plane {number} " * 40,) for number in range(2000)])
        link.commit()
        for name in ("one", "two"):
            record.copy_store(source, tmp_path / name)
            whole = (tmp_path / name).read_bytes()
            again = tmp_path / f"{name}-again"
            before = (folder / record.PAGES).stat().st_size if kept else 0
            blob = blobs.keep_store(tmp_path / name)
            assert blob == hashlib.sha256(whole).hexdigest() and not (tmp_path / name).exists()
            kept.append((blob, whole, (folder / record.PAGES).stat().st_size - before))
            assert record.unfold(folder, blob, again).read_bytes() == whole
            link.execute("UPDATE planes SET name = 'Jointer' WHERE id = 1000")
            link.commit()
        numbers = {sqlite3.connect(tmp_path / f"{name}-again").execute("PRAGMA schema_version").fetchone()[0] for name in ("one", "two")}
        assert numbers == {link.execute("PRAGMA schema_version").fetchone()[0]}
    (first, whole, all_pages), (second, _whole, more) = kept
    assert first != second and all_pages > 200 * record.PAGE_BYTES
    assert 0 < more <= 4 * record.PAGE_BYTES
    assert record.unfold(folder, first, tmp_path / "first").read_bytes() == whole, "the second changed the first"


def test_a_store_file_that_ends_inside_a_page_is_an_error_with_its_name(tmp_path):
    odd = tmp_path / "odd.sqlite"
    odd.write_bytes(b"x" * (record.PAGE_BYTES + 1))
    with pytest.raises(ValueError, match=r"odd\.sqlite is no multiple of 4096"):
        record.Blobs(tmp_path).keep_store(odd)
    assert [path.name for path in tmp_path.iterdir()] == ["odd.sqlite"]


def test_the_copies_of_a_save_are_folded_once_they_are_whole(tmp_path):
    folder = tmp_path / record.BLOBS
    for name in ("save-a/0", "save-a/1.part"):
        (tmp_path / name).mkdir(parents=True)
        (tmp_path / name / "main.sqlite").write_bytes(b"x" * record.PAGE_BYTES)
    folder.mkdir()
    blobs = record.Blobs(folder)
    blobs.fold(tmp_path)
    blobs.fold(tmp_path)
    assert blobs.folded == {"save-a/0": {"main.sqlite": hashlib.sha256(b"x" * record.PAGE_BYTES).hexdigest()}}
    # The hook counts the folders, and a copy that it still writes stays.
    assert {path.relative_to(tmp_path).as_posix() for path in tmp_path.glob("save-a/**/*")} == {
        "save-a/0", "save-a/1.part", "save-a/1.part/main.sqlite"}


def test_a_look_at_the_vault_sees_each_file_and_no_link(tmp_path):
    vault = tmp_path / "vault"
    (vault / "Tools" / "Old").mkdir(parents=True)
    (tmp_path / record.BLOBS).mkdir()
    for name in ("Saw.md", "Tools/Plane.md", "Tools/Old/Adze.md", "Tools/.hidden"):
        (vault / name).write_text(name)
    (vault / "Link.md").symlink_to(vault / "Saw.md")
    (vault / "Linked").symlink_to(vault / "Tools")
    states = record.States(tmp_path, vault, tmp_path, 0)
    seen = states.look(frozenset())["vault"]
    assert set(seen) == {"Saw.md", "Tools/Plane.md", "Tools/Old/Adze.md", "Tools/.hidden"}
    states.take(frozenset())
    for change in (lambda: (vault / "Tools/Plane.md").write_text("Tools/Planf.md"), lambda: (vault / "Saw.md").unlink(),
                   lambda: (vault / "Tools/New.md").write_text("")):
        change()
        assert states.moved(frozenset())
        states.take(frozenset())


#: A save whose engine names a page that lacks its place, twice, and then asks to confirm. Each copy of the store takes most
#: of the budget. It prints the budgets, and what was left for the confirmation.
SLOW_COPIES = """
import json, sys, time, types
from pathlib import Path
from evermatter import read_engine_client, save_protocol

asked, budgets, left = [], [], []
def call(self, frame, deadline, answer=None, *, body=None):
    if frame["op"] == "confirm":
        left.append(deadline - time.monotonic())
        return {"op": "saved"}
    asked.append(frame)
    budgets.append(frame["budget_ms"])
    if len(asked) == 3:
        return {"op": "confirm", "fencing_token": 1}
    return {"op": "saved", "status": "refused", "reason": "unplaced", "unplaced": [str(len(asked))]}

read_engine_client._Connection.call = call
import user_cost_recorder
user_cost_recorder.copy_store = lambda source, target: time.sleep(0.8)
from evermatter import save_route

connection = object.__new__(read_engine_client._Connection)
client = object.__new__(save_protocol.SaveClient)
client._save_ids, client.hard_bound_ms = iter(range(9)), 1000
client._checkout, client._checkin = lambda deadline: connection, lambda connection: None
save_protocol._read = lambda answer, token: types.SimpleNamespace(
    status=answer.get("status", "saved"), reason=answer.get("reason"), unplaced=answer.get("unplaced", []))
save_protocol._confirmed = lambda answer, confirm: {"op": "confirm", "holds": True}
save_route._state = lambda *args, **kw: {}
reply = save_route._ask(
    types.SimpleNamespace(client=client), "add_observation", {}, "a-token",
    {"principal": {}, "given": types.SimpleNamespace(), "store": {"root": "/", "files": ["one"]}}, lambda token: None)
print(json.dumps({"status": reply.status, "budgets": budgets, "left": left, "still": time.monotonic() - save_route.time.monotonic()}))
"""


def test_the_copies_of_the_store_take_nothing_from_the_budget_of_a_save(tmp_path):
    """Catches a recorder that lets Python serve each observation: the budget was gone after two copies of the store."""
    (tmp_path / "packages").mkdir()
    (tmp_path / "out").mkdir()
    record.plant(tmp_path / "packages", tmp_path / "out")
    path = os.pathsep.join([str(tmp_path / "packages"), os.environ.get("PYTHONPATH", ""), str(Path(save_route.__file__).parents[1])])
    done = subprocess.run([sys.executable, "-c", SLOW_COPIES], env={**os.environ, "PYTHONPATH": path},
                          capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 0, done.stderr[-3000:]
    said = json.loads(done.stdout.splitlines()[-1])
    assert said["status"] == "saved" and len(said["budgets"]) == 3 and min(said["budgets"]) > 1000, said
    assert said["left"][0] > 1.5 and abs(said["still"]) < 0.01, said


def test_the_box_of_a_recording_takes_what_every_box_takes(tmp_path):
    """Catches a recording that ends before its first request: an arm gives its ports as numbers and its files as paths."""
    process = record.Plain().popen([sys.executable, "-c", "import sys; print(sys.argv[1:])", 8080, tmp_path],
                                   stdout=subprocess.PIPE, text=True)
    assert process.communicate(timeout=30)[0].strip() == str(["8080", str(tmp_path)])
