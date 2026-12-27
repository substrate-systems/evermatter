"""The totals and the time indexes of a collection say after a save of the engine what they say after Python's save.

The last test draws small collections and calls from a fixed seed. Python serves each call, and the engine saves it again on
a copy of the store as that call found it (`test_record_saves.py`). Every table must be equal, or the engine must have given
the call back by a name. Python then builds the totals and the time indexes again from the rows alone, and must come to what
the engine left. An outside review wrote it.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_total_calls.py``. It takes the
binaries that `test_record_totals.py` takes. ``TOTAL_SEEDS=10-90`` draws from more seeds than the fixed ones.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import shutil
import sqlite3
import subprocess
import threading
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import PUBLIC, call, collection
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_record_saves import DRIVER, Case, _given, asked, compared, store, tool  # noqa: F401
from test_record_totals import LAMP, OTHER_LAMP, accounted, rebuilt, types
from test_save_protocol import client, grant  # noqa: F401

from evermatter import capabilities, init, kbdir, save_protocol, save_state_records, writer_lease
from evermatter import server as server_module
from evermatter.collection_store import (
    capability,
    chain,
    connection,
    history,
    index_migrations,
    rollups,
    timeline_index,
    views,
    writer,
)

pytestmark = pytest.mark.timeout(900)

TITLE, IDENTITY = "Quay ledger", "00000000-0000-4000-8000-0000000000d7"
WHY = "An invented vessel."
FOLDERS = {"nested": "Knowledge Base/Records", "root": "Records"}


class Ask(NamedTuple):
    """One call on the row of a vessel, or a revision of the manifest, which Python alone makes."""

    what: str
    vessel: str = ""
    values: dict[str, Any] = {}
    effective_at: str | None = None
    #: The number of an earlier call whose values this one corrects.
    corrects: int | None = None


class Story(NamedTuple):
    """A collection, and the calls that it gets."""

    fields: dict[str, dict[str, Any]]
    rollups: dict[str, dict[str, Any]]
    asks: list[Ask]
    indexes: dict[str, Any] = {}
    #: The fields with a time index.
    timed: list[str] = []


def manifest(fields: dict[str, Any], rollups: dict[str, Any], indexes: dict[str, Any], version: int = 1) -> str:
    """The text of a manifest."""
    parts = {"rollups": rollups, "indexes": indexes, "item_schema": {"natural_key": ["vessel"], "fields": fields}}
    return (f"---\ntype: collection\nexomem_id: {IDENTITY}\ntitle: {TITLE}\nsemantic_profile: records\ncollection_version: 1\n"
            f"schema_version: {version}\nlifecycle: active\nstorage: {{strategy: sqlite, source: Items, format_version: 1}}\n"
            + yaml.safe_dump({name: part for name, part in parts.items() if part}, allow_unicode=True, sort_keys=False, width=4000) + "---\n")


@pytest.fixture(params=FOLDERS)
def layout(request, monkeypatch) -> str:
    """Where the vault keeps its pages. It is asked for before the vault."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout(request.param))
    return request.param


@pytest.fixture
def judged(layout, vault_root, binary, tmp_path, monkeypatch) -> Callable[[Story], tuple[Counter[str], dict[str, str]]]:  # noqa: F811
    """Serve a story by Python, save it again by the engine, and give what became of each call and what differs."""
    held = tmp_path / "saves"
    held.mkdir()
    database, now = connection.store_path(vault_root), {}
    path = f"{FOLDERS[layout]}/{TITLE}/_collection.md"
    publish, terminal, due = views.PublicationBatch.publish, writer_lease.committed_terminal, index_migrations.backfill_due
    identified = writer.CollectionWriter._identified_collection  # noqa: SLF001

    def copied(name: str) -> None:
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as conn, closing(sqlite3.connect(held / name)) as copy:
            conn.backup(copy)

    def shown(target: Path) -> None:
        while True:
            try:
                if (vault_root / FOLDERS[layout]).exists():
                    shutil.copytree(vault_root / FOLDERS[layout], target, dirs_exist_ok=True)
                return
            except (shutil.Error, FileNotFoundError):
                shutil.rmtree(target, ignore_errors=True)  # the service put another page in place of one

    def finding(self: Any, *args: Any, **named: Any) -> Any:
        if "name" in now:
            now["thread"] = threading.get_ident()
            copied(f"{now['name']}.sqlite")
            # The pages that show the rows, which a save compares with what the store says of them.
            shown(held / f"{now['name']}.files" / FOLDERS[layout])
        return identified(self, *args, **named)

    def publishing(self: Any) -> Any:
        if now.get("thread") == threading.get_ident() and self.committed:
            del now["thread"]
            copied(f"{now['name']}.after")
        return publish(self)

    def answering(*args: Any, **named: Any) -> Any:
        made = terminal(*args, **named)
        if "name" in now:
            now["terminal"] = json.loads(json.dumps(made))
        return made

    def waiting(conn: Any) -> Any:
        """The builds of totals and time indexes go on only where a story says so."""
        return tuple((cid, projection, False, references, False, dates)
                     for cid, projection, _, references, _, dates in due(conn) if projection or references or dates)

    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
    monkeypatch.setattr(index_migrations, "backfill_due", waiting)
    monkeypatch.setattr(views.PublicationBatch, "publish", publishing)
    monkeypatch.setattr(writer.CollectionWriter, "_identified_collection", finding)
    monkeypatch.setattr(writer_lease, "committed_terminal", answering)

    def build(timed: list[str], rows: int | None) -> None:
        """Give the fields their time indexes, and build all that waits from every row or from the first ones."""
        with closing(sqlite3.connect(database, isolation_level=None, timeout=60)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for field in timed:
                    timeline_index.seed(accounted(conn), types(conn, IDENTITY), field, past_limit=True)
                rollups.backfill_batch(conn, IDENTITY, limit=rows or 500)
                while timeline_index.due(conn, IDENTITY):
                    timeline_index.backfill(accounted(conn), types(conn, IDENTITY), limit=rows or 500)
                    if rows is not None:
                        break
            except OverflowError:
                # Python cannot place a time whose own day falls outside of the years 1 to 9999. The build waits for ever.
                conn.execute("ROLLBACK")
                return
            conn.execute("COMMIT")

    async def revise(server: Client, ask: Ask) -> None:
        state = await call(server, "record_memory", {"action": "inspect", "collection": path})
        await call(server, "record_memory", {"action": "revise", "collection": path, "why": "Another register",
                                             "manifest_text": ask.values["text"], **state["lifecycle_guards"]})

    async def run(story: Story) -> list[tuple[str, dict[str, Any]]]:
        calls: list[tuple[str, dict[str, Any]]] = []
        ids: dict[str, str] = {}
        transitions: dict[int, str] = {}
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, path, manifest(story.fields, story.rollups, story.indexes), [])
            await asyncio.to_thread(build, story.timed, None)
            for number, ask in enumerate(story.asks):
                if ask.what == "revise":
                    await revise(server, ask)
                    continue
                if ask.what == "build":
                    await asyncio.to_thread(build, ask.values.get("timed", []), ask.values.get("rows"))
                    continue
                args: dict[str, Any] = {"collection": TITLE, "why": WHY}
                command = {"add": "add_record", "edit": "edit_record", "retract": "change_records"}[ask.what]
                if ask.effective_at is not None:
                    args["effective_at"] = ask.effective_at
                if ask.what == "add":
                    args["item"] = {"vessel": ask.vessel, **ask.values}
                elif ask.vessel not in ids:
                    continue
                elif ask.what == "edit":
                    args |= {"record": ids[ask.vessel], "changes": ask.values}
                    if ask.corrects is not None:
                        if ask.corrects not in transitions:
                            continue
                        args["options"] = {"corrects": transitions[ask.corrects]}
                else:
                    args = {"operation": "records.retract", "arguments": {**args, "item_id": ids[ask.vessel]}}
                name = f"{number:03}_{ask.what}"
                copied(f"{name}.sqlite")
                with capabilities.active_surface(PUBLIC):
                    state = await asyncio.to_thread(save_state_records.state, vault_root, plans=False)
                now.update(name=name)
                result = await server.call_tool(tool(command), args, raise_on_error=False)
                now.pop("thread", None)
                reply = result.structured_content or {}
                files = held / f"{name}.files"
                files.mkdir(exist_ok=True)
                state["record"]["vault"] = str(files)
                kept = {**now, "tool": command, "args": args, "state": state, "reply": reply}
                now.clear()
                leaf = kept.get("terminal", {}).get("leaf_result", {})
                if ask.what != "retract" and leaf:
                    ids[ask.vessel] = reply["id"]
                    transitions[number] = leaf["timeline"]["transition_id"]
                kept["given"] = _given(held / f"{name}.after", kept.get("terminal"), None)
                (held / f"{name}.json").write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
                calls.append((name, kept))
        return calls

    def judge(story: Story) -> tuple[Counter[str], dict[str, str]]:
        calls = asyncio.run(run(story))
        ran = subprocess.run(  # noqa: S603
            [binary, "--exact", DRIVER, "--ignored", "--nocapture"], check=False, capture_output=True, text=True,
            env={**os.environ, "EVERMATTER_RECORD_CAPTURES": str(held)})
        fates, faults = Counter(), {}
        for name, kept in calls:
            answer = held / f"{name}.made"
            if not answer.exists():
                faults[name] = f"the engine gave no answer: {ran.stderr[-1500:]}"
                continue
            made = json.loads(answer.read_text(encoding="utf-8"))
            fates["calls"] += 1
            if "refused" in made:
                # A call that Python refuses too says nothing of what the engine leaves to it.
                if "terminal" not in kept and not kept["reply"]:
                    fates["Python broke"] += 1
                fates[f"{made['refused']}{'' if 'terminal' in kept else ', as Python'}"] += 1
                continue
            fates["saved"] += 1
            asked = f"{kept['tool']} {json.dumps(kept['args'], ensure_ascii=False)[:1500]}\n"
            if "terminal" not in kept:
                faults[name] = f"{asked}Python refuses it: {json.dumps(kept['reply'])[:600]}"
                continue
            try:
                fault = compared(kept, Case(name, kept["tool"], {}), held)
            except Exception as error:  # noqa: BLE001 - Python's own check of the chain fails in many ways
                fault = f"Python cannot follow the chain of the engine's save: {type(error).__name__}: {error}"
            with closing(sqlite3.connect(held / f"{name}.sqlite")) as conn:
                is_whole = conn.execute("SELECT NOT EXISTS(SELECT 1 FROM rollup_definitions WHERE state='building') "
                                        "AND NOT EXISTS(SELECT 1 FROM field_span_state WHERE ready=0)").fetchone()[0]
            if is_whole:
                fates["built again"] += 1
                fault += "\n".join(rebuilt(held / f"{name}.sqlite"))
            if fault:
                faults[name] = asked + fault
        shutil.rmtree(held)
        held.mkdir()
        return fates, faults

    return judge


REDUCTIONS = {
    "number": ["count", "sum", "avg", "min", "max", "latest"], "integer": ["count", "sum", "avg", "min", "max", "latest"],
    "boolean": ["count", "latest"],
}
EVERY = ["count", "min", "max", "latest"]
LONG = "\u6e2f" * 1300
DAYS = ["2026-03-02", "2026-03-08", "2026-03-09", "2025-12-28", "2025-12-29", "2026-01-01", "2024-02-29", "0001-01-01",
        "9999-12-31", "9999-12-27", "2026-W10-1", "20260302", "2026-02-30"]
INSTANTS = ["2026-03-01T23:30:00Z", "2026-03-02T00:00:00Z", "2026-03-01T23:59:59.999999-00:01", "2026-03-02T00:00:00+14:00",
            "2025-12-31T23:59:59.5Z", "2026-01-01T00:00:00.500000+00:00", "2026-03-08T12:00:00-00:00", "2026-03-08T12:00:00.120-23:59",
            "2026-03-09T00:00:00+23:59", "1969-12-31T23:59:59.999999Z", "0001-01-01T00:00:00Z", "0001-01-02T00:00:00+23:59",
            "9999-12-31T23:59:59.999999Z", "9999-12-31T10:00:00-05:00", "2026-03-02 10:00:00Z", "2026-03-02t10:00:00Z",
            "2026-03-02T10:00:00,5Z", "2026-03-02T10:00Z", "2026-03-02T10:00:00", "2026-03-02T10:00:00.1234560Z"]
POOLS: dict[str, list[Any]] = {
    "number": [0, 1, 1.0, -1, 0.0, -0.0, 0.1, 0.2, 0.3, 2.5, -2.5, 1 / 3, 1e-4, 9.9e-5, 123456789012345.6, 999999999999999.9, 1e15, 1e16,
               1e300, -1e300, 5e-324, 2**53 + 1, 2**63 - 1, -(2**63), 2**63, 2**80, -(2**64), 4.35, 100, 1200.0, True, "1", "2.5"],
    "integer": [0, 1, -1, 7, 100, 2**31, 2**53, 2**53 + 1, 2**63 - 1, -(2**63), 2**63, -(2**70), 1.0, 2.5, True, "3"],
    "boolean": [True, False, 1, "true"],
    "date": DAYS, "datetime": INSTANTS,
    "enum": ["", "true", "1", "2.5", "\u00c9toile", "E\u0301toile", 1, 2.5, -3, 0.1, 100, True, False, "sloop"],
    "string": ["", " ", "a", "B", "b", "caf\u00e9", "cafe\u0301", "\u00e4\u0323", "a\u0323\u0308", "\U0001f30a", "\uffee", "\u05d0\u05d1", "null", "1", "true",
               "2026-03-02", "two\r\nlines", "two\nlines", "tab\there", "del\x7f", "\u0085", "\u2028", "\"q\" \\ /", "~", LONG, "z" * 300, "#", "- a"],
    "link": [LAMP, OTHER_LAMP],
    "zone": ["+02:00", "-05:00", "-00:00", "+00:00", "Z", "+23:59", "-23:59", "+5:30", "somewhere", "", "+14:00"],
}
#: The values of each pool that the engine leaves to Python. A story has few of them: another save then goes on from the row
#: that Python stored.
ODD: dict[str, list[Any]] = {
    "number": [9.9e-5, 1e15, 1e16, 1e300, -1e300, 5e-324, 2**63, 2**80, -(2**64), True, "1", "2.5"],
    "integer": [2**63, -(2**70), 1.0, 2.5, True, "3"], "boolean": [1, "true"], "date": ["2026-02-30"],
    "datetime": INSTANTS[14:19], "string": ["two\r\nlines", "tab\there", "del\x7f", "\u0085", "\u2028"], "link": [LAMP, OTHER_LAMP],
}
NAMES = ["day", "at", "tons", "crew", "Tons", "afloat", "rig", "Rig", "home", "note", "Note", "\u00e9tat", "e\u0301tat", "zz top", "item_key",
         "values", "rows", "9 lives", "\u6e2f"]


#: Two texts of 16 digits lie equally far from such a number: the size in KiB of a file of 8 800 000 001 bytes, and one of
#: the 131 072 steps between 0 and 1.
HALFWAY = [8_800_000_001 / 1024, 65_537 / 131_072]


def drawn(seed: int, saves: int = 30) -> Story:
    """A collection and calls on it, as chance gives them."""
    draw = random.Random(seed)  # noqa: S311
    fields: dict[str, dict[str, Any]] = {"vessel": {"type": "string", "required": True}}
    kinds = ["date", "datetime", "number", "integer", *draw.choices(list(REDUCTIONS) + ["enum", "string", "string", "link", "date", "datetime"], k=6)]
    for name, kind in zip(draw.sample(NAMES, len(kinds)), kinds, strict=True):
        fields[name] = {"type": kind}
        if kind == "enum":
            domain = draw.choice([POOLS["enum"], [1, 2.5, -3, 0.1, 100], ["", "sloop", "\u00c9toile", "1"], [True, False]])
            fields[name]["enum"] = draw.sample(domain, draw.randint(1, len(domain)))
    fields["zone"] = {"type": "string"}
    for spec in fields.values():
        if spec["type"] == "datetime" and draw.random() < 0.5:
            spec["offset"] = "zone"
    names = [name for name in fields if name != "vessel"]
    draw.shuffle(names)
    fields = {"vessel": fields["vessel"], **{name: fields[name] for name in names}}
    times = [name for name in names if fields[name]["type"] in ("date", "datetime")]

    def totals() -> dict[str, Any]:
        found = {}
        for number in range(draw.randint(1, 5)):
            time = draw.choice(times)
            others = [name for name in fields if name != time]
            values = {}
            for name in draw.sample(others, draw.randint(0, 5)):
                ops = REDUCTIONS.get(fields[name]["type"], EVERY)
                if fields[name]["type"] == "enum" and all(type(each) is bool for each in fields[name]["enum"]):
                    ops = ["count", "latest"]
                values[name] = draw.sample(ops, draw.randint(1, len(ops)))
            found[f"total_{number}"] = {"bucket": draw.choice(["day", "week"]), "timestamp": time,
                                        "group_by": draw.sample(others, draw.choice([0, 0, 1, 2, 4])), "values": values}
        return found

    # Few values of each field, so that rows share buckets, tie, and take each other's place.
    pools, odd = {}, {}
    for name in names:
        kind = "zone" if name == "zone" else fields[name]["type"]
        odd[name] = ODD.get(kind, [])
        pool = [value for value in fields[name].get("enum") or POOLS[kind] if repr(value) not in [repr(each) for each in odd[name]]]
        if kind == "number":
            pool += [*HALFWAY, *(draw.choice([-1, 1]) * draw.random() * 10 ** draw.randint(-2, 14) for _ in range(12))]
        pools[name] = draw.sample(pool, min(len(pool), draw.choice([2, 3] if name in times else [2, 3, 5, 12])))

    def value(name: str, empty: float) -> Any:
        dice = draw.random()
        if dice < empty:
            return None
        return draw.choice(odd[name] if odd[name] and (dice > 0.97 or not pools[name]) else pools[name] or [None])

    rows: list[str] = []
    gone: list[str] = []
    asks: list[Ask] = []
    past = [None, None, None, "2026-01-05", "2026-01-06", "2026-01-06T10:00:00.25+02:00", "2025-12-31T23:59:59Z", "1969-07-20"]
    vessels = ["heron one", "Heron One", "brent \u00e9", "brent e\u0301 two", "gannet 3", "petrel \U0001f30a", "eider four", "skua " * 40 + "end"]
    draw.shuffle(vessels)
    totals_now, timed = totals(), draw.sample(list(fields), draw.choice([0, 1, 4]))

    first = totals_now
    # The engine serves no collection whose field is marked `filterable` or `sortable`, so the indexes have names here.
    indexes = {f"by_{number}": {"keys": [{"field": name, "direction": draw.choice(["asc", "desc"])}
                                         for name in draw.sample(list(fields), draw.randint(1, 3))]} for number in range(draw.choice([0, 1, 3]))}

    def given(chance: float) -> dict[str, Any]:
        return {name: value(name, 0.12) for name in names if draw.random() < (0.85 if name in times else chance)}

    for _ in range(saves):
        time, dice = draw.choice(past), draw.random()
        if (len(rows) < 3 or dice < 0.2) and vessels:
            rows.append(vessels.pop())
            asks.append(Ask("add", rows[-1], given(0.6), time))
        elif gone and dice < 0.35:
            rows.append(gone.pop())
            asks.append(Ask("add", rows[-1], given(0.6), time if draw.random() < 0.3 else None))
        elif dice < 0.45 and len(rows) > 1:
            gone.append(rows.pop(draw.randrange(len(rows))))
            asks.append(Ask("retract", gone[-1]))
        elif dice < 0.48:
            asks.append(Ask("build", values={"rows": draw.choice([None, 1, 2]), "timed": timed}))
        elif dice < 0.51:
            totals_now = totals()
            asks.append(Ask("revise", values={"text": manifest(fields, totals_now, indexes)}))
        elif dice < 0.6 and any(ask.what == "edit" for ask in asks):
            at = draw.choice([at for at, ask in enumerate(asks) if ask.what in ("add", "edit")])
            of = asks[at]
            changes = {name: value(name, 0) for name in of.values if draw.random() < 0.5 and name in pools}
            asks.append(Ask("edit", of.vessel, changes, time, at))
        elif rows:
            changes = {name: value(name, 0.15) for name in draw.sample(names, draw.randint(1, 3))}
            asks.append(Ask("edit", draw.choice(rows), changes, time))
    return Story(fields, first, asks, indexes, timed)


LEDGER = {"vessel": {"type": "string", "required": True}, "day": {"type": "date"}, "tons": {"type": "number"}, "crew": {"type": "integer"}}


@pytest.fixture
def ledger(layout, vault_root, monkeypatch) -> str:  # noqa: F811
    """The path of the collection of a test that has the engine as a process."""
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
    return f"{FOLDERS[layout]}/{TITLE}/_collection.md"


@pytest.mark.parametrize("number", HALFWAY)
def test_python_saves_on_after_the_engine_took_in_a_number_halfway_between_two_texts(
        number: float, ledger, vault_root, store, client, grant, tmp_path) -> None:  # noqa: F811
    """A person logs a file's size in KiB and is told that it is saved. An engine that prints the other one of the two
    texts hashes another row than Python reads. Python then calls the history broken, and saves nothing more in that
    collection."""
    (tmp_path / "journal").mkdir()

    async def run() -> tuple[bool, dict[str, Any], str]:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, ledger, manifest(LEDGER, {}, {}), [{"vessel": "brent one", "crew": 1}])
            row = (await call(server, "query_records", {"collection": TITLE}))["rows"][0]["id"]
            assert await asyncio.to_thread(grant) is None
            item = {"vessel": "heron one", "tons": number}
            reply = await asyncio.to_thread(asked, vault_root, client, store, "add_record", {"collection": TITLE, "why": WHY, "item": item})
            assert reply.status == save_protocol.SAVED, reply
            after = await server.call_tool(
                "edit_record", {"collection": TITLE, "why": WHY, "record": row, "changes": {"crew": 2}}, raise_on_error=False)
            with closing(sqlite3.connect(store[0])) as conn:
                conn.row_factory = sqlite3.Row
                try:
                    history.verify(conn, IDENTITY)
                except chain.StoreChainError as error:
                    return after.is_error, after.structured_content or {}, str(error)
            return after.is_error, after.structured_content or {}, ""

    failed, reply, broken = asyncio.run(run())
    assert (failed, reply.get("outcome"), broken) == (False, "committed", ""), "Python's edit of the other row"


@pytest.mark.parametrize("number", HALFWAY)
def test_a_total_keeps_a_number_halfway_between_two_texts_as_python_does(number: float, judged) -> None:
    """Catches a least, greatest or latest value of a day, or a group of a total, with another last digit than the row that
    it is taken from."""
    total = {"bucket": "day", "timestamp": "day", "group_by": [], "values": {"tons": ["min", "max", "latest"]}}
    fates, faults = judged(Story(LEDGER, {"by_day": total, "by_tons": {**total, "group_by": ["tons"], "values": {}}},
                                 [Ask("add", "heron one", {"day": "2026-03-02", "tons": number})]))
    assert fates["saved"] == 1, fates
    assert not faults, "\n".join(faults.values())


def _seeds() -> list[int]:
    first, _, last = os.environ.get("TOTAL_SEEDS", "1-2").partition("-")
    return list(range(int(first), int(last or first) + 1))


@pytest.mark.parametrize("seed", _seeds())
def test_a_drawn_save_leaves_what_pythons_save_leaves(seed: int, layout: str, judged) -> None:
    """Catches a total, a member of a bucket or an entry of a time index that the engine leaves otherwise than Python."""
    fates, faults = judged(drawn(2 * seed + (layout == "root")))
    print(f"seed {seed}: {json.dumps(fates)}")
    assert not faults, "\n\n".join(f"{name}: {text}" for name, text in faults.items())
    assert fates["saved"] > 0, fates
