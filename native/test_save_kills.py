"""Each kind of save that the core makes, in the real service, when the core and the worker die in it or the caller hangs up.

A person sends a save and the service ends in the middle of it, or the answer never comes. The same call comes again, as
an agent sends it, with a key of its own and without one. Then the store has the save once, and the answer says so.
`native/test_save_chain.py` ends each kind at named steps, in processes of its own. Here the engine is the installed one,
which knows no steps, and the moment is drawn from the time that the last save of the kind took.

Run it as ``native/test_save_route.py``: ``PYTHONPATH=tests:src:benchmarks:native pytest -p conftest native/test_save_kills.py``.
``SAVE_KILL_SEEDS=5,6`` draws other moments. A failure names its seed in the id of the test.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import sqlite3
import time
import zipfile
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import date, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple
from unittest import mock

import httpx
import pytest
from read_door_service import Service
from test_read_door_service import created, store_mode_service
from test_read_engine import built_engine  # noqa: F401
from test_save_commit_hostile import REMOVALS, REMOVED
from test_save_route import CHECK, INTAKE, _confirmed, _made, _until_none_waits
from test_store_save_settling import LOST_REPLY, WARMING
from write_conformance import cases
from write_conformance.cases_pack_export import UNCHECKED

from evermatter import save_route, state_migration
from evermatter.collection_store import connection

pytestmark = pytest.mark.timeout(1200)

SEEDS = [int(seed) for seed in os.environ.get("SAVE_KILL_SEEDS", "20270101").split(",")]
ALONE = {"unlinked_reason": "An invented remark stands alone."}
MOORINGS, PLANS = "Invented moorings", cases.plans("root")
OUTINGS = PLANS[1]["arguments"]["manifest_path"]
#: How many saves of a kind may miss the drawn moment, which a busy machine moves, before the test says so.
TRIES = 6
#: The same for a test that needs a kill on each side of the commit. The time between the commit and the answer is short, and
#: a busy machine moves the kill past it.
TRIES_FOR_BOTH = 20
#: A block in the page of an original. After a start the service writes that page anew without the block, whoever saved it.
BLOCK = re.compile(rb"^governance_companion:\n(?: .*\n)+", re.MULTILINE)
#: The names under which Python, and never the core, makes files of a save: `.exomem-pending-` is the record beside a page in
#: the bin before the commit, and `.exomem-batch-` is a work folder. After a death they stay, and nothing reads them.
UNREAD = re.compile(r"(?:^|/)\.exomem-(?:pending|batch)-[0-9a-f]{32}")
#: What puts a page on the due list from its save on.
EXPECTED = "\n## Prediction\n\n- id: p1\n- check_by: 2026-08-01\n\nThe gauge holds.\n"
#: The worker takes one order at a time from the file ``order``, for the next save of its command that it puts to the core.
#: ``sent`` and ``confirmed`` say from when the time ``after`` runs until the core is killed: from the first question of the
#: save, or from the worker's last word before the commit. The worker kills itself ``then`` later. While ``hang`` is there it
#: keeps its answer. ``told`` holds how long each save of the core took from both points, for each kill whether the core
#: had yet to answer when it was dead, each order whose moment never came, and the files that Python began to write for the
#: save itself, beside its pages, once the core was dead, each at a place where none stood.
FAULTS = """
import json, os, signal, threading, time
from pathlib import Path
from evermatter import preserve, read_engine_supervisor, save_check, save_protocol, service_manager

# The processes come back at once and as often as they are killed, and a save is checked right after it.
read_engine_supervisor.ReadEngineSupervisor.__init__.__kwdefaults__.update(backoff_first=0.1, backoff_max=0.1, probe_seconds=0.5)
service_manager.Supervisor.__init__.__kwdefaults__.update(restart_limit=1000)
save_check.GATHER_SECONDS = 1.0
save_check.BEHIND_SAVES = 1 << 30  # the worker dies more often than the checks can follow, and `_is_sound` waits for them
order, told, hang = (Path(os.environ["EVERMATTER_LOG_DIR"]).with_name(name) for name in ("order", "told", "hang"))
put, saves, write = save_protocol.SaveClient.save, {}, preserve.batch_atomic_write

def tell(**said):
    with told.open("a") as log:
        log.write(json.dumps(said) + "\\n")

def writing(writes, **options):
    writes = list(writes)
    tell(python=[str(each.path) for each in writes if each.path.suffix != ".md" and not each.path.exists()])
    return write(writes, **options)

class Save:
    def __init__(self, command, engine):
        self.command, self.engine, self.began, self.confirmed = command, engine, time.perf_counter(), None
        self.answered, self.order = threading.Event(), {}
        if order.exists() and json.loads(order.read_text())["command"] == command:
            self.order = json.loads(order.read_text())
            order.unlink()

    def reached(self, point):
        if self.order.get("from") == point:
            threading.Thread(target=self.kill, args=(self.order["after"], self.order["then"])).start()
            self.order = {}

    def kill(self, after, then):
        time.sleep(after)
        try:
            os.kill(self.engine, signal.SIGKILL)
        except ProcessLookupError:  # another one runs by now
            tell(missed=self.command)
            return
        preserve.batch_atomic_write = writing
        tell(killed=self.command, inside=not self.answered.is_set())
        time.sleep(then)
        os.kill(os.getpid(), signal.SIGKILL)

def asking(self, command, args, *, token, confirm, **options):
    if (save := saves.get(token)) is None:  # a core that lacks the place of a page is asked again for the same save
        saves.clear()
        save = saves[token] = Save(command, self._engine[0])
        save.reached("sent")

    def confirming(fencing_token):
        said = confirm(fencing_token)
        save.confirmed = time.perf_counter()
        save.reached("confirmed")
        return said

    reply = put(self, command, args, token=token, confirm=confirming, **options)
    if reply.reason != save_protocol.UNPLACED:
        save.answered.set()
        if save.order:  # the core gave the save back before the point
            save.order = {}
            tell(missed=command)
    if reply.status == save_protocol.SAVED:
        now = time.perf_counter()
        tell(saved=command, sent=now - save.began, confirmed=now - save.confirmed)
        while hang.exists():
            time.sleep(0.02)
    return reply

save_protocol.SaveClient.save = asking
"""
#: What the checks of the saves say, which saves of the core wait for one, and the saves that a person is told of as failed,
#: each with the input that is kept of it. The status also counts a save that Python made under a claim of the core, until the
#: next turn of the checks. Nothing wakes them for that one, because it holds nothing of the core's to check.
SAID = """
import json, os, sqlite3
from contextlib import closing
from pathlib import Path
from evermatter import save_check, save_settle, write_intake
from evermatter.collection_store import connection
from evermatter.governance.principal import library_scope
vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
with library_scope():
    failed = [item for item in write_intake.read(vault)["items"] if not item.get("superseded")]  # a later save closed those
    if failed:  # the service makes the list with its first entry
        with closing(sqlite3.connect(f"file:{write_intake.store_path(vault)}?mode=ro", uri=True)) as intake:
            intake.row_factory = sqlite3.Row
            kept = {row["id"]: dict(row) for row in intake.execute("SELECT * FROM intake")}
        said = ("scope", "updated_at", "kept_custody", "target_collection", "target_item", "argument_digest", "resend_digest")
        for item in failed:
            row = kept[item["ref"].rpartition("/")[2]]
            item.update(text=str(row["arguments"]), row={name: row.get(name) for name in said})
    waiting = None  # asked before the status, which then says what the checks found in each save that waits no more
    if (record := save_check._read(vault)) is not None:
        with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
            by_python = {key for key, in store.execute("SELECT key FROM store_meta WHERE value = ?", (save_settle.BY_PYTHON,))}
        waiting = [token for token in save_check._unchecked(vault, record, save_check._now_ms())
                   if save_settle.RESULT + token not in by_python]
    print(json.dumps({"checks": save_check.status(vault), "unchecked": waiting, "failed": failed}, default=str))
"""
#: The due list that the service left behind, by the kind of what is due and by page. With ``rebuilt`` it is made anew first.
DUE = """
import json, os
from pathlib import Path
from evermatter import due_state
from evermatter.governance.principal import library_scope
vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
if rebuilt:
    with library_scope():
        due_state.reconcile(vault)
print(json.dumps((due_state.load(vault) or {}).get("categories")))
"""
#: The last commit that the due list of a running service has followed, as its file says, and the store's last commit.
FOLLOWED = """
import dataclasses, json, os
from contextlib import closing
from pathlib import Path
from evermatter import due_state_queue
from evermatter.collection_store import connection
vault = Path(os.environ["EVERMATTER_VAULT_PATH"])
with closing(connection.open_reader(connection.store_path(vault), governed=False)) as store:
    covered = due_state_queue._read_covered(vault)
    later = store.execute("SELECT path, operation, origin, reason FROM store_audit WHERE seq > ?", ((covered or {}).get("audit", 0),))
    print(json.dumps([covered, {"lost": False, **dataclasses.asdict(due_state_queue.points_at(store))}, later.fetchall()]))
"""
ROWS = {"add_record": "query_records", "edit_record": "query_records",
        "add_plan_item": "query_plan_items", "edit_plan_item": "query_plan_items"}
#: The commands that only an operation of `manage_memory` reaches, by the operations that are tested for them. A move and a
#: removal each leave a line in the log and find nothing at the old place a second time, so either would show if it were made
#: twice. An append would show too, but it is no save of the core: the audit has no rule for it, and so it is missing from
#: `save_route._ACCEPTED`. An accepted suggestion has its cases in `native/test_links_saved.py`.
OPERATIONS = {"files.move": "manage_memory_file", "files.delete": "manage_memory_file", "pack.export": "manage_packs",
              "connections.create_entity": "connect_memory", "schema.save": "schema_memory"}
#: What is tested, each under the name of its command or of its operation.
KINDS = (*(command for command in save_route._OPEN if command not in OPERATIONS.values()), *OPERATIONS)
#: The ones that leave a file with no page of its own in the store, or take one away: an original, the file at the old
#: place of a page, the bin, a zip.
WITH_FILES = ("save_evidence", "files.move", "files.delete", "pack.export")


def _run(service: Service, code: str) -> Any:
    """What ``code`` prints as JSON, with the settings of the service and in the layout of its vault."""
    return service.run(f"import os\nfrom evermatter import layout\nos.environ.update({service.settings!r})\n"
                       f"layout.bind(os.environ['EVERMATTER_VAULT_PATH'])\n{code}")


def _day(mark: str) -> str:
    """A due day of its own for each mark: a plan item has no field that takes any text and is not its name."""
    return (date(2030, 1, 1) + timedelta(int(mark[2:-1]))).isoformat()


def _calls(service: Service) -> dict[str, Callable[[str], dict[str, Any]]]:
    """For each of `KINDS`, a save that holds ``mark`` and that would show in the vault if it were made twice."""
    pump, winch = (created(service, title, f"The invented {title.lower()} is green.\n{EXPECTED}")["path"]
                   for title in ("Pump care", "Winch care"))

    def made(title: str, text: str) -> str:
        """The path of a new note, which the next save takes."""
        reply = _answered(service, "create_note", {"title": title, "type": "insight", **ALONE,
                                                   "content": f"{text}\n\n## Observations\n- [finding] It is thin.\n{EXPECTED}"}, None)
        assert "error" not in reply, reply
        service.until(lambda: not _owed(service), 60)
        (path,) = _pages(service, f"\ntitle: {title}\n")
        return path

    def replaced(mark: str) -> dict[str, Any]:
        """A note in the place of a new one. The core leaves a note that took the place of another to Python."""
        return {"note": made(f"Gauge sheet {service.number}", "As new."), "title": f"Gauge log {mark}", "why": "An invented change.",
                **ALONE, "content": f"The gauge said {mark}.\n\n## Observations\n- [finding] The gauge is steel.\n{EXPECTED}"}

    def moved(mark: str) -> dict[str, Any]:
        """A note to a folder of its own. It holds the mark before too, so one that is left behind or that is gone shows.
        Its name stays that of its title: the due list counts the pages whose name is another one, and only a list that is
        made anew counts them again."""
        older = PurePosixPath(made(f"Gauge card {service.number}", f"The gauge said {mark}."))
        return {"old_path": str(older), "new_path": str(older.parent / mark / older.name)}

    skill = "Skills/gauge-care/SKILL.md"
    reply = _answered(service, "manage_memory", {"operation": "files.create", "arguments": {"path": skill, "content": (
        "---\nname: gauge-care\ndescription: Use when a gauge is read.\nevermatter_id: 00000000-0000-4000-8000-0000000f0001\n"
        "status: active\n---\n\nKeep the gauge dry.\n")}}, None)
    assert "error" not in reply, reply

    def registered(mark: str) -> dict[str, Any]:
        """A form of its own in the registry of forms, whose text the caller has just read."""
        asked = {"operation": "schema.inspect", "arguments": {"subject": "document-forms", "limit": 1}}
        return {"subject": "document-forms", "why": f"Read {mark}.", "proposal": {"upsert": {f"{mark}-sheet": {"label": "An invented sheet"}}},
                "expected_hash": _answered(service, "inspect_memory", asked, None)["content_hash"]}

    return {
        "add_observation": lambda mark: {"note": pump, "category": "finding", "text": f"The gauge said {mark}.", **ALONE},
        "create_note": lambda mark: {"title": f"Buoy {mark}", "type": "insight", **ALONE,
                                     "content": f"The gauge said {mark}.\n\n## Observations\n- [finding] The buoy floats.\n{EXPECTED}"},
        "edit_note": lambda mark: {
            "note": winch, "action": "replace_text", "old_text": "## Observations", "why": "An invented change.",
            "new_text": f"The gauge said {mark}.\n\n## Observations", **ALONE},
        "supersede_note": replaced,
        "save_episode": lambda mark: {"subject": f"Round {mark}", "summary": f"The gauge said {mark}.", "worked_on": ["Read it"]},
        "add_record": lambda mark: {"collection": MOORINGS, "why": f"Read {mark}.", "item": {"buoy": mark, "note": "new"}},
        "edit_record": lambda mark: {
            "collection": MOORINGS, "why": f"Read {mark}.", "changes": {"note": mark},
            "record": _row(service, "query_records", MOORINGS, buoy="kept")["id"]},
        "add_plan_item": lambda mark: {"collection": OUTINGS, "why": f"Read {mark}.", "item": {"title": mark}},
        "edit_plan_item": lambda mark: {
            "collection": OUTINGS, "why": f"Read {mark}.", "changes": {"due": _day(mark)},
            "plan_item": _row(service, "query_plan_items", OUTINGS, title="kept")["id"]},
        "save_source": lambda mark: {"title": f"Gauge table {mark}", "source_kind": "app-note", "content": f"The gauge said {mark}.\n"},
        "save_evidence": lambda mark: {"scope": "Invented harbour", "category": "Gauge logs", "name": f"gauge {mark}.txt",
                                       "text": f"The gauge said {mark}.\n"},
        "files.move": lambda mark: {"operation": "files.move", "arguments": moved(mark)},
        "files.delete": lambda mark: {"operation": "files.delete", "arguments": {
            "path": made(f"Gauge note {mark}", f"The gauge said {mark}."), "confirm": True}},
        "connections.create_entity": lambda mark: {"operation": "connections.create_entity", "arguments": {
            "entity_type": "concept", "name": f"Gauge {mark}", "summary": f"The gauge said {mark}."}},
        "schema.save": lambda mark: {"operation": "schema.save", "arguments": registered(mark)},
        "pack.export": lambda mark: {"operation": "pack.export", "arguments": {"pack": f"gauge-{mark}", "accept": [*UNCHECKED],
            "selection": {"version": "1.0.0", "title": f"Gauge {mark}", "description": "An invented pack.", "skills": [skill]}}},
    }


def _rows(service: Service, tool: str, collection: str) -> list[dict[str, Any]]:
    """The rows as a reader gets them."""
    return service.mcp(tool, {"collection": collection, "limit": 100}, service.owner)["rows"]


def _row(service: Service, tool: str, collection: str, **values: str) -> dict[str, Any]:
    (row,) = [row for row in _rows(service, tool, collection) if values.items() <= row.items()]
    return row


def _store(service: Service) -> closing[sqlite3.Connection]:
    return closing(sqlite3.connect(f"file:{service.state() / connection.STORE_FILENAME}?mode=ro", uri=True))


def _count(data: bytes, text: str) -> int:
    return BLOCK.sub(b"", data).count(text.encode())


def _pages(service: Service, text: str) -> dict[str, str]:
    """The pages that hold the text, also in their path, without the entries that keep an earlier text of a page."""
    with _store(service) as store:
        found = store.execute("SELECT path, CAST(body AS TEXT) FROM store_pages "
                              "WHERE instr(path, ?1) OR instr(CAST(body AS TEXT), ?1)", (text,))
        return {path: body for path, body in found if "/history/" not in path}


def _files(service: Service, text: str) -> dict[Path, tuple[int, int]]:
    """How often the path and the bytes of each file of the vault hold the text, those of a zip by the files in it. A page's
    file follows its page, so this waits until each stands, and until the start of the service has taken away the files that
    a dead core had staged."""
    vault, found = service.root / "vault", {}
    service.until(lambda: not _owed(service) and not any((vault / "_UploadStage").glob("*.part")), 60)
    for file in vault.rglob("*"):
        path = file.relative_to(vault).as_posix()
        # The published copy of the store follows the store by a timer of its own.
        if not file.is_file() or "/history/" in path or "_Collections" in file.parts or UNREAD.search(path):
            continue
        data = file.read_bytes()
        if zipfile.is_zipfile(file):
            with zipfile.ZipFile(file) as packed:
                data = b"\n".join(packed.read(name) for name in packed.namelist())
        if any(held := (path.count(text), _count(data, text))):
            found[file] = held
    return found


def _owed(service: Service) -> int:
    """What the service has yet to derive or to write out of the pages in its store."""
    with _store(service) as store:
        ((owed,),) = store.execute("SELECT (SELECT count(*) FROM store_projection_queue) + (SELECT count(*) FROM store_derivation_queue)")
    return owed


@contextmanager
def serving(folder: Path, engine: Path, calls: Callable[[Service], dict[str, Callable[[str], dict[str, Any]]]]) -> Iterator[Service]:
    """A service whose core and worker take orders to die, with the saves that ``calls`` gives it."""
    with store_mode_service(folder, engine, layout="root") as found:
        # A new vault keeps its originals in a shared pool, which the core leaves to Python. This one is an older vault.
        state_migration.clear_shared_originals_intent(found.root / "vault", authority_check=lambda: True)
        packages = next((found.root / "release").glob("lib/python*/site-packages"))
        (packages / "save_kills.py").write_text(FAULTS)
        (packages / "z_save_kills.pth").write_text("import os, sys; 'EVERMATTER_LOG_DIR' in os.environ and __import__('save_kills')\n")
        # The commands that a release can switch on, by its own settings. A caller waits for its save in place of a receipt.
        found.running(**{f"{save_route.SETTING_PREFIX}{command.upper()}": "on" for command in save_route._OPEN},
                      EVERMATTER_SAVE_AUDIT="on", EVERMATTER_BUSY_INTAKE_AFTER_SECONDS="600")
        found.owner, found.intake, found.number = found.token(), found.run(INTAKE), 0
        found.listed, found.refused = set(), []
        for tool, arguments in (
            ("add_record", {"collection": MOORINGS, "why": "An invented round.", "new_collection": {"natural_key": ["buoy"]},
                            "item": {"buoy": "kept", "note": "none"}}),
            PLANS, ("add_plan_item", {"collection": OUTINGS, "why": "An invented aim.", "item": {"title": "kept"}}),
        ):
            reply = _answered(found, tool, arguments, None)
            assert "error" not in reply, (reply, found.tail())
        found.calls = calls(found)
        yield found


@pytest.fixture(scope="module")
def service(tmp_path_factory, built_engine) -> Iterator[Service]:  # noqa: F811
    with serving(tmp_path_factory.mktemp("kills"), built_engine, _calls) as found:
        assert {*found.calls} == {*KINDS}
        assert {OPERATIONS.get(kind, kind) for kind in KINDS} == {*save_route._OPEN}, "a kind of save that a release can switch on has no case here"
        yield found


def _answered(service: Service, command: str, arguments: dict[str, Any], key: str | None) -> dict[str, Any]:
    """The answer to the call, sent again as long as the service is away, or says that it is busy or not warm yet."""
    until, last, service.refused = time.monotonic() + 180, None, []
    while time.monotonic() < until:
        try:
            last = _confirmed(lambda: service.mcp(command, arguments, service.owner, key=key))
        except (httpx.HTTPError, AssertionError, KeyError, ValueError, TimeoutError) as error:
            last = repr(error)[:2000]
        else:
            refused = last.get("error") or {}
            if last.get("state") != "queued" and not refused.get("retryable") and refused.get("code") not in WARMING:
                return last
            service.refused.append(last)
        time.sleep(0.2)
    raise AssertionError(f"{command} was never answered: {last}\n{service.tail()}")


class Kind:
    """The saves of one command, or of one of its operations, each with a mark of its own. ``tool`` names what a caller calls for
    them, where that has another name."""

    #: The kinds that change a page which already has the mark.
    OF_A_MARKED_PAGE: tuple[str, ...] = ("files.move", "files.delete")

    def __init__(self, service: Service, command: str, *, keyed: bool, tool: str | None = None) -> None:
        self.service, self.command, self.keyed = service, command, keyed
        #: The tool that a caller uses, and the command under which the worker puts the save to the core.
        self.tool, self.put = ("manage_memory", OPERATIONS[command]) if command in OPERATIONS else (tool or command, command)
        self.rows_of = (ROWS[command], MOORINGS if command.endswith("record") else OUTINGS) if command in ROWS else None
        #: The arguments of each save, by its mark.
        self.sent: dict[str, dict[str, Any]] = {}
        self.shown = _day if command == "edit_plan_item" else str
        #: What the vault holds before a save and after one that nothing stopped, and how long the core took for that one.
        self.unsaved, self.once, self.took = self._undisturbed()

    @property
    def is_new_each_time(self) -> bool:
        """Whether a call that is sent again asks for another save, as an export without a key does."""
        return self.command == "pack.export" and not self.keyed

    def new(self) -> tuple[str, dict[str, Any], str | None]:
        self.service.number += 1
        mark = f"zq{self.service.number}z"
        self.sent[mark] = self.service.calls[self.command](mark)
        return mark, self.sent[mark], f"key-{mark}" if self.keyed else None

    def told(self) -> list[dict[str, Any]]:
        file = self.service.root / "told"
        return [json.loads(line) for line in file.read_text().splitlines()] if file.exists() else []

    def held(self, mark: str) -> dict[str, Any]:
        """What the store holds of the save with this mark, and the vault beside it."""
        if self.rows_of is None:
            files = {"files": sorted(_files(self.service, mark).values())} if self.command in WITH_FILES else {}
            return {"pages": sorted((path.count(mark), _count(body.encode(), mark)) for path, body in _pages(self.service, mark).items()), **files}
        with _store(self.service) as store:
            ((changes,),) = store.execute("SELECT count(*) FROM txns WHERE why = ?", (f"Read {mark}.",))
        return {"rows": sum(self.shown(mark) in row.values() for row in _rows(self.service, *self.rows_of)), "changes": changes}

    def beside(self, mark: str) -> dict[Path, tuple[int, int]]:
        """The files of the save that are no page of the store. Each has what tells it from a later one in its place. An export
        that has no key gives none: its call sent again is a new export, and each export replaces the last zip of its version."""
        pages = {self.service.root / "vault" / path for path in _pages(self.service, mark)}
        files = _files(self.service, mark).keys() - pages if self.command in WITH_FILES and not self.is_new_each_time else ()
        return {file: (file.stat().st_ino, file.stat().st_mtime_ns) for file in files}

    def _undisturbed(self) -> tuple[dict[str, Any], dict[str, Any], dict[str, float]]:
        """The first save that the core makes: the first ones after a start of the worker or of the core may be Python's."""
        until, pause = time.monotonic() + 180, 0.25
        while time.monotonic() < until:
            mark, arguments, key = self.new()
            before, unsaved = len(self.told()), self.held(mark)
            assert self.command in self.OF_A_MARKED_PAGE or not any(unsaved.values()), (mark, unsaved)
            answer = _answered(self.service, self.tool, arguments, key)
            if made := [each for each in self.told()[before:] if each.get("saved") == self.put]:
                once = self.held(mark)
                assert once != unsaved, (mark, answer, once)
                return unsaved, once, made[-1]
            # Python's save leaves its page to the view writer, and the core names no page in a folder whose files are behind
            # the store. Without a pause each save of Python would send the next one to Python too.
            time.sleep(pause)
            pause = min(2 * pause, 8)
        raise AssertionError(f"the core makes no {self.command}: {dict(_made(self.service, self.put))}\n{self.service.tail()}")

    def is_true(self, mark: str, answer: dict[str, Any], *, of_the_core: bool) -> None:
        """The save stands once, and the answer says so and names what stands."""
        _until_none_waits(self.service)
        said = (self.command, self.keyed, mark, answer)
        assert self.held(mark) == self.once, f"{[*map(str, _files(self.service, mark))]}\n{said}\n{self.service.tail()}"
        code = (answer.get("error") or {}).get("code")
        if code is None and answer.get("state") == "failed" and answer.get("committed"):
            code = LOST_REPLY  # the queue sent the save again, and says the same of it
        if not of_the_core and (answer.get("sync") or {}).get("reason") == "advice_not_attached":
            self.service.listed.add(mark)  # Python saved it, and what its first answer would have said besides is lost
        if code is not None:
            # The answer of a save by Python can be lost with it. The core keeps the answer in the save's own commit.
            assert code == LOST_REPLY and not of_the_core, (said, self.service.tail())
            self.service.listed.add(mark)
        elif answer.get("reply_recorded") is False:
            # Python saved it and stopped before it had kept its answer. The save is then named as its caller named it. The
            # service knows no name for what an operation of `manage_memory` changes, and says only that it is saved. An accepted
            # suggestion names no page, and the mark is in the title of its page.
            sent, unnamed = self.sent[mark], "Saved" if self.command in OPERATIONS else mark
            path = PurePosixPath(next((sent[name] for name in ("title", "subject", "note", "collection", "scope") if name in sent), unnamed))
            name = path.parent.name if path.name == "_collection.md" else path.stem
            assert not of_the_core and name in answer["user_summary"], said
            self.service.listed.add(mark)  # the answer that could say what the save left out is lost, so the list names it too
        elif (answer.get("queued_write") or {}).get("state") == "applied":
            assert answer["committed"], said  # the receipt of a save that the queue had sent again, which names no row or page
        elif self.rows_of is not None:
            (row,) = [row for row in _rows(self.service, *self.rows_of) if self.shown(mark) in row.values()]
            assert answer["id"] == row["id"], (said, row)
        elif self.command in WITH_FILES:
            vault = self.service.root / "vault"
            named = {file.relative_to(vault).as_posix() for file, (in_path, _) in _files(self.service, mark).items() if in_path}
            if self.command == "files.delete":  # its short answer names the page that went, and not its place in the bin
                named = {self.sent[mark]["arguments"]["path"]}
            assert any(json.dumps(path) in json.dumps(answer) for path in named), (said, named)
        elif self.command == "schema.save":
            assert mark in json.dumps(answer), said  # it names the entry of the registry, and no page, whoever saves it
        else:
            # The answer names a page by its id once the page's file is written, and by its path before. The one to a
            # replacement names both notes, and only the new one has the mark in its place.
            named = {answer.get("path"), *(answer.get("paths") or ())}
            for page in (answer, *(answer.get("pages") or ())):
                if "id" in page:
                    named.add(self.service.mcp("read_page", {"page": page["id"]}, self.service.owner)["path"])
            assert named & {path for path, body in _pages(self.service, mark).items() if "superseded_by:" not in body}, said


def _by_core(service: Service) -> set[str]:
    """The saves of the core, by the answers that it keeps. Python keeps none for a save that it made under a claim of the core."""
    with _store(service) as store:
        return {key for key, value in store.execute("SELECT key, value FROM store_meta WHERE key GLOB 'core.result.*'")
                if json.loads(value).get("by") != "python"}


class Death(NamedTuple):
    """One save in which the core and then the worker were killed."""

    mark: str
    arguments: dict[str, Any]
    key: str | None
    #: Whether the kill met the save before its caller had an answer, and whether the core's commit stood by then.
    inside: bool
    stood: bool
    #: Whether Python had begun by then to write a file of the save itself, one that is no page.
    python: bool


def _die(kind: Kind, chance: random.Random, *, point: str, since: float = 0, share: float = 1, then: float = 0.3) -> Death:
    """Send a save and kill the core between ``since`` and ``share`` of the time that it takes from ``point`` on."""
    mark, arguments, key = kind.new()
    service, before, made = kind.service, len(kind.told()), _by_core(kind.service)
    order, worker, first = service.root / "order", service.pid("worker"), None
    order.write_text(json.dumps({"command": kind.put, "from": point, "after": chance.uniform(since, share) * kind.took[point],
                                 "then": chance.uniform(0, then)}))
    try:
        first = service.mcp(kind.tool, arguments, service.owner, key=key)
    except (httpx.HTTPError, AssertionError, KeyError, ValueError, TimeoutError):
        pass  # the worker took the answer with it
    if order.exists():
        order.unlink()  # the core was not asked
    else:  # the answer can come before the kill
        try:
            service.until(lambda: any({"killed", "missed"} & {*each} for each in kind.told()[before:]), 30)
        except AssertionError:
            if first is None or service.process.poll() is not None:
                raise
            # The core lacked the place of a page to the end, so Python made the save and the moment never came.
    inside = [each["inside"] for each in kind.told()[before:] if "killed" in each]
    if inside:
        service.until(lambda: service.pid("worker") not in (None, worker), 120)
    stood = bool(_by_core(service) - made)
    python = any(mark in path for each in kind.told()[before:] for path in each.get("python", ()))
    print(f"{kind.command}: {mark} killed from {point}, inside {inside}, committed {stood}, Python {python}, said {str(first)[:80]}")
    # The worker can die with an answer that it had from the core, so the caller says whether the kill came before its own.
    return Death(mark, arguments, key, any(inside) or bool(inside) and stood and first is None, stood, python)


def _die_in(kind: Kind, chance: random.Random, wanted: str | None = None) -> str | None:
    """One save in which the core and then the worker are killed, and the same call again. On which side of the commit the
    kill met the save, ``before`` or ``after``, or None when it did not. The moment is drawn for the side that is ``wanted``."""
    service, point = kind.service, {"before": "sent", "after": "confirmed"}.get(wanted or "") or chance.choice(("sent", "confirmed"))
    died = _die(kind, chance, point=point, **({"since": 0.5, "share": 2} if wanted == "after" else {}))
    left = kind.beside(died.mark) if died.stood else {}
    answer = _answered(service, kind.tool, died.arguments, died.key)
    print(f"  then {len(service.refused)} refusals and {str(answer)[:80]}")
    if kind.command == "save_evidence" and died.python and (answer.get("error") or {}).get("code") == "ARTIFACT_EXISTS":
        # The core's save was withdrawn, and the worker died while Python made its own. Python gives the file its name before
        # the commit of its page, with or without a core, so such a death leaves a file without a page, whose name is taken.
        # That is no save of the core, so this death says nothing of one.
        assert not died.stood, (died, answer)
        service.listed.add(died.mark)
        return None
    if died.stood and not kind.is_new_each_time:  # a caller that is told to wait must not take the save for lost
        denied = [each for each in service.refused if any(words in str(each.get("error")) for words in ("Nothing was saved", "Not saved"))]
        assert not denied, denied
    kind.is_true(died.mark, answer, of_the_core=died.stood)
    assert left.items() <= kind.beside(died.mark).items(), (died, answer, "the repeated call wrote a file again")
    return ("after" if died.stood else "before") if died.inside else None


def _hang_up_in(kind: Kind) -> bool:
    """One save whose caller goes away between the commit and the answer, and the same call again. Whether the core made it."""
    mark, arguments, key = kind.new()
    service, before = kind.service, len(kind.told())
    hang = service.root / "hang"

    def hung_up(method: str, url: str, **request: Any) -> bool:
        """Send the request, and close its connection once the save stands."""
        async def whole() -> bool:
            async with httpx.AsyncClient(timeout=None, trust_env=False) as client:
                call = asyncio.create_task(client.request(method, url, **request))
                while not call.done() and not any("saved" in each for each in kind.told()[before:]):
                    await asyncio.sleep(0.01)
                return call.cancel()

        return asyncio.run(asyncio.wait_for(whole(), 120))

    hang.touch()
    try:
        with mock.patch.object(service, "ask", hung_up):
            is_lost = service.post_mcp(kind.tool, arguments, service.owner, key=key)
    finally:
        hang.unlink()
    left = kind.beside(mark) if is_lost else {}
    answer = _answered(service, kind.tool, arguments, key)
    kind.is_true(mark, answer, of_the_core=is_lost)
    assert left.items() <= kind.beside(mark).items(), (mark, answer, "the repeated call wrote a file again")
    return is_lost


def _is_sound(service: Service, command: str) -> None:
    """The store, the files of its pages and the checks of the saves agree, and nobody is told of a save that failed
    other than one that is ``listed``: nobody sent it again, or Python saved it and its answer was lost."""
    found: dict[str, Any] = {}

    def written() -> bool:
        try:
            found.update(_run(service, CHECK))
        except AssertionError as error:  # a page of the store has no file yet
            found["owed"] = str(error)[-400:]
        return found["owed"] == 0

    try:
        service.until(written, 60)
    except AssertionError as error:
        error.add_note(f"The store and the files: {found}")
        raise
    assert found.pop("pages") > 4
    assert found == {"integrity": ["ok"], "references": 0, "records": True, "receipts": [True, []], "hashes": [],
                     "files": [], "owed": 0}

    def checked() -> bool:
        found.update(_run(service, SAID))
        return found["unchecked"] == []

    try:
        service.until(checked, 180)
    except AssertionError as error:
        error.add_note(f"The checks of the saves: {found['unchecked']} wait, {found['checks']}")
        raise
    checks = found["checks"]
    assert (checks["differences"], checks["withdrawn"], checks["given_up"]) == ([], {}, []), checks
    assert any(share["judged"] for name, share in checks["judged_by_request"].items()
               if command in name.split()), checks  # a command with several operations counts under each of them
    wrongly = [each for each in found["failed"] if not any(mark in each["text"] for mark in service.listed)]
    service.listed.update(mark for each in wrongly for mark in re.findall(r"zq\d+z", each["text"]))  # fails one test, and no later one
    assert not wrongly, json.dumps(wrongly)


EACH = pytest.mark.parametrize("command", KINDS)
KEYED = pytest.mark.parametrize("keyed", [True, False], ids=["with-key", "without-key"])


@EACH
@KEYED
@pytest.mark.parametrize("seed", SEEDS)
def test_a_save_in_which_the_core_and_the_worker_die_is_made_once(service: Service, seed: int, keyed: bool, command: str) -> None:
    """Catches a save that is lost, made twice or half there after the service died in it, and an answer to the repeated
    call that says otherwise than the store. A run proves something only when one kill fell before the commit of a save and
    one fell between the commit and the answer, so the test draws until both did."""
    chance, met = random.Random(f"{seed} {keyed} {command}"), set[str | None]()
    for _ in range(TRIES_FOR_BOTH):
        wanted = "before" if "after" in met else "after" if "before" in met else None
        met.add(_die_in(Kind(service, command, keyed=keyed), chance, wanted))
        if met >= {"before", "after"}:
            break
    missed = {"before", "after"} - met
    assert not missed, f"seed {seed}: no kill met a save of {command} {' or '.join(sorted(missed))} its commit\n{service.tail()}"
    Kind(service, command, keyed=keyed)  # the core saves on after it
    _is_sound(service, command)


@EACH
@KEYED
def test_a_save_whose_caller_hangs_up_before_the_answer_is_made_once(service: Service, keyed: bool, command: str) -> None:
    """Catches a second save for a caller that lost its connection after the commit and sends the call again, and an answer
    that then does not name the first one."""
    kind = Kind(service, command, keyed=keyed)
    # The core gives a save back while something else commits, so a busy machine needs more tries.
    assert any(_hang_up_in(kind) for _ in range(TRIES_FOR_BOTH)), f"the core made no {command} whose caller hung up\n{service.tail()}"
    _is_sound(service, command)


def _due(service: Service, *, rebuilt: bool) -> dict[tuple[str, str], Any]:
    """The due list of a service that is stopped: what each page has under each kind of due thing."""
    kinds = _run(service, f"rebuilt = {rebuilt}\n{DUE}")
    return {(kind, page): entry for kind, pages in kinds.items() for page, entry in pages.items()}


@EACH
def test_a_save_that_rolled_back_and_is_not_sent_again_is_told_once(service: Service, command: str) -> None:
    """Catches a save that is gone with the processes that made it, while nobody tells the person, or tells it twice, or
    without the text to send again."""
    kind, chance = Kind(service, command, keyed=True), random.Random(f"{SEEDS[0]} alone {command}")
    for _ in range(TRIES):
        died = _die(kind, chance, point="sent", share=0.5, then=0)
        if died.inside and not died.stood:
            break
        _answered(service, kind.tool, died.arguments, died.key)
    else:
        raise AssertionError(f"no kill rolled a save of {command} back")
    told: list[dict[str, Any]] = []

    def is_told() -> bool:
        told[:] = [each for each in _run(service, SAID)["failed"] if died.mark in each["text"]]
        return bool(told)

    try:
        service.until(is_told, 90)
    except AssertionError as error:
        held = kind.held(died.mark)
        if command in OPERATIONS and held == kind.unsaved:
            _is_sound(service, command)
            pytest.xfail("the service keeps the call only of a save that declares what it changes, and no operation of "
                         "`manage_memory` that is tested here does, whoever saves it: \"Keep the input of a `manage_memory` "
                         "save\" in the tasks of `move-the-evermatter-core-to-rust`, due 15 January 2027")
        error.add_note(f"The store holds {held} of the save, and the list of failed saves does not name it.")
        raise
    service.listed.add(died.mark)
    assert [(each["state"], each["error"]["message"]) for each in told] == [("failed", "Nothing was saved.")], told
    held = kind.held(died.mark)
    assert held == kind.unsaved, (held, told)
    _is_sound(service, command)


@pytest.mark.parametrize(("command", "dies"), [
    *(pytest.param(command, True, id=f"{command}-dies") for command in KINDS),
    pytest.param("supersede_note", False, id="supersede_note-lives")])
def test_the_due_list_follows_a_save(service: Service, command: str, dies: bool) -> None:
    """Catches a page that never comes on the due list, or never leaves it, because the process that had to write the list
    died after the commit. The service that lives shows what the list makes of a save by itself, without the rebuild that
    a start of the service makes after such a death."""
    service.stop()
    _due(service, rebuilt=True)
    service.running(**service.settings)
    kind = Kind(service, command, keyed=True)
    if dies:
        chance = random.Random(f"{SEEDS[0]} due {command}")
        assert any(_die_in(kind, chance) for _ in range(TRIES)), service.tail()
    _is_sound(service, command)
    last, followed = f"zq{service.number}z", []

    def has_followed() -> bool:
        """Whether the list has read each change of a page. A file that is no page changes nothing due, so the row of the file
        watcher for it moves no point of the list. The zip of an export gets one, whoever makes the export. The log page
        is never due, so a save that changes no other page leaves the list where it is, whoever makes it."""
        followed[:] = covered, now, later = _run(service, FOLLOWED)
        pages = [path for path, *_ in later if path.endswith(".md") and path.rpartition("/")[2] != "log.md"]
        return {**(covered or {}), "audit": now["audit"]} == now and not pages

    try:
        service.until(has_followed, 90)
    except AssertionError as error:
        error.add_note(f"The due list follows no more: {followed}")
        raise
    service.stop()
    kept, made = _due(service, rebuilt=False), _due(service, rebuilt=True)
    service.running(**service.settings)
    if command in ("create_note", "supersede_note", "files.move", "files.delete"):
        assert any(last in page for _, page in made) is (command != "files.delete"), "control: the page is due, and one in the bin is not"
    apart = {each: (kept.get(each), made.get(each)) for each in kept.keys() | made.keys() if kept.get(each) != made.get(each)}
    assert not apart


def test_a_removed_source_leaves_the_saves_that_file_one_to_python(service: Service) -> None:
    """Catches a Source that its owner removed for good and that comes back through the core, which cannot tell which one it
    is. Python makes each save that files a Source or an original, in the same call, and the core makes the others."""
    filing = [Kind(service, command, keyed=True) for command in ("save_source", *WITH_FILES)]
    with closing(sqlite3.connect(service.state() / connection.STORE_FILENAME, timeout=30, isolation_level=None)) as store:
        for statement in (REMOVALS, REMOVED):
            store.execute(*statement)
        try:
            for kind in filing:
                made = Counter[str]()
                for _ in range(TRIES):  # Python can have another reason before the core is asked, such as a busy store
                    before, (mark, arguments, key) = _made(service, kind.put), kind.new()
                    kind.is_true(mark, _answered(service, kind.tool, arguments, key), of_the_core=False)
                    made += _made(service, kind.put) - before
                    if made["sources_removed"]:
                        break
                assert made["sources_removed"] == 1 and not made["core"], (kind.command, made)
            for command in KINDS:
                if command not in {kind.command for kind in filing}:
                    Kind(service, command, keyed=True)  # the core makes it
        finally:
            store.execute("DROP TABLE store_removals")
