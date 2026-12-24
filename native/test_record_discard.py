"""The engine throws a refused row away as Python does: the same rows in every table, the same files and the same result.

Each call below goes to the public tool of a Python server, and the engine makes it again on a copy of the store as that
call found it (`test_record_saves.py`). Each refused row comes from a real save that Python refused. Python writes no
transaction for a discard, so its clock is in no row, and the answer names no audit entry.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_discard.py``. It takes the binary
that `test_record_saves.py` takes.
"""

from __future__ import annotations

import asyncio
import fcntl
import itertools
import json
import os
import pickle
import shutil
import sqlite3
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest
import test_record_saves as saves
from fastmcp import Client
from read_conformance import fixtures
from read_door_service import Service
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import call, collection
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import save, vault_root  # noqa: F401
from test_record_bulk import driven, manifest
from test_record_saves import (
    Case,
    add,
    asked,
    captured,
    change,
    compared,
    difference,
    edit,
    pages,  # noqa: F401
    store,  # noqa: F401
    tables,
)
from test_save_protocol import CALLER, client, grant  # noqa: F401
from test_save_route import ON, _made, _on_core, _until_none_waits, service  # noqa: F401
from write_conformance import cli, drawn, served
from write_conformance.cases import BY_ID, OPEN
from write_conformance.score import OPENING

from evermatter import save_protocol, save_route
from evermatter import server as server_module
from evermatter.collection_store import chain, connection, history

pytestmark = pytest.mark.timeout(900)

SHELF, SHED, FILES = "Seed shelf", "Tool shed", "Quay places"
FIELDS = """  fields:
    plant: {type: string, required: true}
    sown: {type: date}
    pots: {type: integer}
    note: {type: string}
"""
#: A collection with dates, totals and a page of its history, one beside it, and one that is kept in files.
SEEDS = manifest(0xD0, SHELF, """dated: {starts: sown}
rollups:
  by_week: {bucket: week, timestamp: sown, group_by: [plant], values: {pots: [sum, max]}}
item_schema:
  natural_key: [plant]""", FIELDS)
TOOLS = manifest(0xD1, SHED, "item_schema:\n  natural_key: [plant]", FIELDS)
PLACES = (manifest(0xD2, FILES, "", "")[0], manifest(0xD2, FILES, "item_schema:\n  natural_key: [plant]", FIELDS)[1].replace(
    "storage: {strategy: sqlite, source: Items, format_version: 1}", "storage: {strategy: markdown-items, source: Items, format_version: 1}"))
WHY = "An invented count of pots."
LONGEST = "\u00c9" * 256


def refused_row(name: str, plant: str, title: str = SHELF, **more: Any) -> Case:
    return add(name, "args_unported", collection=title, item={"plant": plant, "pots": "many", **more})


def discard(name: str, held: str, reason: str | None = None, /, *, title: str = SHELF, **more: Any) -> Case:
    return change(name, "discard", reason, held=held, collection=title, **{"why": WHY, **more})


def discard_id(name: str, held: str, reason: str, title: str = SHELF) -> Case:
    """A discard of an id that no refused case of this run has."""
    return Case(name, "change_records", {"operation": "records.discard", "arguments": {
        "collection": title, "held": held, "why": WHY}}, reason)


CASES = [
    add("a_plant", collection=SHELF, item={"plant": "Basil", "sown": "2026-01-02", "pots": 2}),
    edit("another_count", "Basil", collection=SHELF, changes={"pots": 3}),
    refused_row("a_wrong_plant", "Thyme", note="Two lines\nand a \"quote\""),
    edit("a_wrong_count", "Basil", "args_unported", collection=SHELF, changes={"pots": "many"}),
    refused_row("a_second_wrong_plant", "\u00c9tude sage"),
    refused_row("a_wrong_tool", "Dibber", SHED),
    discard("no_reason", "a_wrong_plant", "args_unported", why=""),
    discard("too_long_a_reason", "a_wrong_plant", "args_unported", why=LONGEST + "x"),
    discard("two_lines_of_reason", "a_wrong_plant", "args_unported", why="One.\nTwo."),
    discard("a_setting_too_many", "a_wrong_plant", "args_unported", item_id="Thyme"),
    discard("of_another_collection", "a_wrong_tool", "args_unported"),
    discard_id("no_such_id", "00000000-0000-5000-8000-000000000000", "args_unported"),
    discard_id("no_id_at_all", "0" * 32, "args_unported"),
    discard_id("an_id_of_an_older_release", "0" * 24, "args_unported"),
    discard_id("a_path_for_an_id", "../../_collection", "args_unported"),
    discard_id("in_files", "0" * 32, "name_unresolved", FILES),
    # The first of two goes, and the second one stays.
    discard("an_append", "a_wrong_plant"),
    discard("the_same_again", "a_wrong_plant", "args_unported"),
    add("a_row_after_it", collection=SHELF, item={"plant": "Thyme", "pots": 1}),
    discard("an_update", "a_wrong_count", why="Es waren drei T\u00f6pfe \u2014 \u65e5\u672c \U0001f331"),
    edit("the_row_of_the_update", "Basil", collection=SHELF, changes={"pots": 4}),
    discard("the_longest_reason", "a_second_wrong_plant", why=LONGEST),
    edit("once_the_pages_are_gone", "Basil", collection=SHELF, changes={"pots": 5}),
    # The same call is refused under the same id as before. Python makes the discard while it still takes the old page away.
    refused_row("the_second_wrong_plant_again", "\u00c9tude sage"),
    discard("away_once_more", "a_second_wrong_plant"),
    discard("in_another_collection", "a_wrong_tool", title=SHED),
    add("the_last_row", collection=SHELF, item={"plant": "\u00c9tude sage", "pots": 5}),
]
DISCARDS = [case.name for case in CASES if case.reason is None and case.args.get("operation") == "records.discard"]

GIVEN = saves._given  # noqa: SLF001


def given(after: Path, terminal: dict[str, Any] | None, held: str | None) -> dict[str, Any]:
    """The ids of the call. A discard draws one: the token under which the page of the refused row goes."""
    said = GIVEN(after, terminal, held)
    if terminal is None or terminal["leaf_result"]["operation"] != "discard":
        return said
    with closing(sqlite3.connect(after)) as conn:
        (install,), = conn.execute(
            "SELECT install_json FROM projection_state WHERE path=?", terminal["leaf_result"]["affected_paths"]).fetchall()
    return {**said, "request_id": terminal["request_id"], "receipt_id": terminal["receipt_id"], "ids": [json.loads(install)["token"]]}


async def row_id(server: Client, title: str, named: str, *, store: Path) -> str:  # noqa: F811
    """The id of the row, once Python has taken the page of every discard before this case away."""
    def is_clean() -> bool:
        with closing(sqlite3.connect(f"{store.as_uri()}?mode=ro", uri=True)) as conn:
            return not conn.execute("SELECT 1 FROM projection_state p WHERE kind='held' "
                                    "AND NOT EXISTS(SELECT 1 FROM held_candidates h WHERE h.view_path=p.path)").fetchall()

    await asyncio.to_thread(saves.until, is_clean, 60)
    rows = (await call(server, "query_records", {"collection": title, "limit": 100}))["rows"]
    return next(row["id"] for row in rows if row["plant"] == named)


async def prepare(vault: Path, server: Client) -> None:
    for path, text in (SEEDS, TOOLS):
        await collection(server, path, text, [])
    await asyncio.to_thread(save, vault, *PLACES)  # Python makes none of its kind any more, and serves the old ones
    await saves.plans(server)  # `captured` waits for the folder of the plans too


@pytest.fixture
def captures(vault_root, tmp_path, monkeypatch) -> Path:  # noqa: F811
    monkeypatch.setattr(saves, "_given", given)
    monkeypatch.setattr(saves, "row_id", partial(row_id, store=connection.store_path(vault_root)))
    return captured(vault_root, tmp_path / "saves", monkeypatch, CASES, partial(prepare, vault_root))


#: The tables whose rows a discard of Python changes, before its page is taken away.
CHANGED = {"held_candidates", "projection_state"}


def changed(before: Path, after: Path) -> set[str]:
    return {line.split(":", 1)[0] for line in difference(before, after).splitlines()}


def thrown_away(name: str, held: Path) -> str:
    """What the engine did otherwise than Python in this discard, or nothing."""
    kept, made = (json.loads((held / f"{name}.{end}").read_text(encoding="utf-8")) for end in ("json", "made"))
    if "refused" in made:
        return f"refused: {made}"
    lines = [difference(held / f"{name}.after", held / f"{name}.sqlite")]
    # As text, for the order of the names. A discard has no advice that could be left out.
    if json.dumps(kept["terminal"]) != json.dumps(made["terminal"]):
        lines += [f"python: {json.dumps(kept['terminal'])}", f"engine: {json.dumps(made['terminal'])}"]
    (saved,) = made["intents"]
    assert saved["row_saved"].endswith("/_collection.md")
    assert kept["terminal"]["leaf_result"]["audit_correlation"] is None
    with closing(sqlite3.connect(held / f"{name}.sqlite")) as conn:
        conn.row_factory = sqlite3.Row
        chain.verify_store_chain(conn)
        history.verify(conn, kept["terminal"]["leaf_result"]["collection_id"])
    return "\n".join(line for line in lines if line)


#: What another writer changes between the decision and the turn, and the name of the refusal.
OVERTAKEN = {
    **{name: (saves.OVERTAKEN[name], "conflict") for name in ("generation", "manifest", "history", "totals", "next_encoding", "other_table")},
    # An `edit_record` or an `add_record` went on from the refused row, or another discard was first.
    "resumed": ("DELETE FROM held_candidates", "args_unported"),
    "another_kind": ("UPDATE held_candidates SET kind='view-correction'", "args_unported"),
    "page_going": ("UPDATE projection_state SET state='pending' WHERE kind='held'", "args_unported"),
    "page_put_again": ("UPDATE projection_state SET published_sha256='another' WHERE kind='held'", "collection_shape"),
}
#: The same before the decision.
STORED = {
    "a_correction_of_a_page": "UPDATE held_candidates SET kind='view-correction'",
    "in_quarantine": "UPDATE held_candidates SET quarantined=1",
    "not_yet_published": "UPDATE projection_state SET state='pending' WHERE kind='held'",
}


def _linked(page: Path) -> None:
    page.rename(page.with_name("Another name.md"))
    page.symlink_to(page.with_name("Another name.md"))


def _folder(page: Path) -> None:
    page.unlink()
    page.mkdir()


def _linked_folder(page: Path) -> None:
    folder = page.parent
    folder.rename(folder.with_name("Another folder"))
    folder.symlink_to(folder.with_name("Another folder"), target_is_directory=True)


#: What stands where Python put the page of the refused row.
FILED: dict[str, Callable[[Path], object]] = {
    "gone": Path.unlink,
    "written_in": lambda page: page.write_bytes(page.read_bytes() + b"I asked Ines.\n"),
    "a_link": _linked,
    "a_folder": _folder,
    "a_second_name": lambda page: os.link(page, page.with_name("Another name.md")),
    "in_a_folder_that_is_a_link": _linked_folder,
}


def test_a_discard_stores_what_python_stores(captures, binary):  # noqa: F811
    """Catches a wrong byte in any row, a history that moves although Python writes none, and an answer that differs in
    any field. Catches a discard that the engine makes although Python refuses it, one of a row that went on or of a page
    that somebody wrote in, and one that takes more away than the refused row."""
    for name, (change_of, _) in OVERTAKEN.items():
        saves._again(captures, f"overtaken_{name}", "an_append", between=change_of)  # noqa: SLF001
    for name, statement in STORED.items():
        saves._again(captures, name, "an_append")  # noqa: SLF001
        with closing(sqlite3.connect(captures / f"{name}.sqlite")) as conn, conn:
            assert conn.execute(statement).rowcount
    for name, spoil in FILED.items():
        kept = saves._again(captures, name, "an_append")  # noqa: SLF001
        (page,) = (captures / f"{name}.files").rglob(f"{kept['args']['arguments']['held']}.md")
        spoil(page)
    before = {name: tables(captures / f"{name}.sqlite") for name in DISCARDS}
    for name in DISCARDS:
        shutil.copyfile(captures / f"{name}.sqlite", captures / f"{name}.before")
    driven(binary, captures)

    calls = {case.name: json.loads((captures / f"{case.name}.json").read_text(encoding="utf-8")) for case in CASES}
    found = {case.name: thrown_away(case.name, captures) if case.name in DISCARDS else compared(calls[case.name], case, captures)
             for case in CASES}
    assert not any(found.values()), "\n\n".join(f"{name}\n{text[:3000]}" for name, text in found.items() if text)
    made = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in captures.glob("*.made")}
    asked_for = {**{f"overtaken_{name}": reason for name, (_, reason) in OVERTAKEN.items()},
                 **dict.fromkeys(STORED, "args_unported"), **dict.fromkeys(FILED, "collection_shape")}
    assert {name: made[name] for name in asked_for} == {name: {"refused": reason} for name, reason in asked_for.items()}
    for name in DISCARDS:
        after = tables(captures / f"{name}.sqlite")
        assert changed(captures / f"{name}.before", captures / f"{name}.sqlite") == CHANGED, name
        assert len(after["held_candidates"]) == len(before[name]["held_candidates"]) - 1, name
    # The collection has a page of its history, and a discard leaves it alone.
    assert any("_history.md" in row for row in before["an_append"]["projection_state"])


def throw(vault: Path, client: Any, store: Any, held: str, **more: Any) -> save_protocol.SaveReply:  # noqa: F811
    return asked(vault, client, store, "change_records", {"operation": "records.discard", "arguments": {
        "collection": SHELF, "held": held, "why": WHY}}, **more)


def kept(store: Any) -> dict[str, str]:  # noqa: F811
    """The refused rows that wait on their published pages, each with its page."""
    with closing(sqlite3.connect(f"{store[0].as_uri()}?mode=ro", uri=True)) as conn:
        return dict(conn.execute("SELECT h.held_id,h.view_path FROM held_candidates h JOIN projection_state p ON p.path=h.view_path "
                                 "WHERE p.state='current' ORDER BY h.held_id"))


async def refuse(server: Client, store: Any, *plants: str) -> list[str]:  # noqa: F811
    """Have Python refuse a new row for each plant, and give the ids under which it keeps them once their pages stand."""
    ids = []
    for plant in plants:
        said = await server.call_tool("add_record", {
            "collection": SHELF, "why": WHY, "item": {"plant": plant, "pots": "many"}}, raise_on_error=False)
        ids.append(said.structured_content["error"]["retry"]["arguments"]["held"])
    await asyncio.to_thread(saves.until, lambda: {*ids} <= {*kept(store)}, 60)
    return ids


def test_a_discard_lands_only_as_it_was_decided(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a discard under a policy that came between its plan and its commit, one beside a machine that took the lease
    over, one for a caller who may not see everything, and one of a page that changed in that time."""
    (tmp_path / "journal").mkdir()

    async def made() -> list[str]:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await prepare(vault_root, server)
            return await refuse(server, store, "Thyme")

    (held,) = asyncio.run(made())
    page = vault_root / kept(store)[held]
    text = page.read_bytes()

    def refused(**more: Any) -> str | None:
        assert grant() is None
        before = tables(store[0])
        reply = throw(vault_root, client, store, held, **more)
        assert (reply.status, tables(store[0])) == (save_protocol.REFUSED, before), more
        return reply.reason

    def taken(_token: int) -> str:
        raise RuntimeError("another machine has the lease")

    def meanwhile(change: Callable[[], object]) -> str | None:
        """Hold the vault's boundary until the engine has planned the discard and waits for its turn, and ``change`` then."""
        waits = tmp_path / "waiters"  # the engine makes it when it asks for its turn
        waits.unlink(missing_ok=True)
        with (tmp_path / "lock").open("a+") as lock, ThreadPoolExecutor(1) as one:
            fcntl.flock(lock, fcntl.LOCK_EX)
            reason = one.submit(refused)
            while not waits.exists():
                assert not reason.done(), reason.result()
                time.sleep(0.001)
            change()
            fcntl.flock(lock, fcntl.LOCK_UN)
            return reason.result()

    assert refused(confirm=lambda _token: "another policy") == "conflict"
    assert refused(confirm=taken) == "no_lease"
    assert meanwhile(lambda: page.write_bytes(text + b"I asked Ines.\n")) == "collection_shape"
    page.write_bytes(text)
    assert meanwhile(lambda: os.link(page, tmp_path / "another name.md")) == "collection_shape"
    (tmp_path / "another name.md").unlink()

    assert grant() is None
    before = tables(store[0])
    call_args = {"operation": "records.discard", "arguments": {"collection": SHELF, "held": held, "why": WHY}}
    reply = client.save(
        "change_records", call_args, token=save_protocol.new_token(), budget_ms=5000, store=store[1](),
        state=saves.stated(vault_root, "change_records"), confirm=lambda _token: "g",
        principal={**CALLER, "unrestricted": False}, given=save_protocol.Given.here(request_id="r", receipt_id=None),
        digests={"governance": "g"})
    assert (reply.status, reply.reason, tables(store[0])) == (save_protocol.REFUSED, "connector_boundary", before)

    assert throw(vault_root, client, store, held).status == save_protocol.SAVED


def test_python_goes_on_after_a_discard(vault_root, store, client, grant, tmp_path):  # noqa: F811
    """Catches a refused row that is thrown away twice, one after the other, at the same time or by one request that is sent
    again, and a store in which Python cannot inspect, save the row that was refused, or find it."""
    (tmp_path / "journal").mkdir()

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await prepare(vault_root, server)
            first, second, third = await refuse(server, store, "Thyme", "Sage", "Mint")
            files = kept(store)
            assert await asyncio.to_thread(grant) is None
            same = save_protocol.Given.here(request_id="00000000-0000-4000-8000-0000000000bb", receipt_id=None)
            reply = await asyncio.to_thread(throw, vault_root, client, store, first, given=same)
            assert reply.status == save_protocol.SAVED, reply
            for more in ({"given": same}, {}):
                again = await asyncio.to_thread(throw, vault_root, client, store, first, **more)
                assert (again.status, again.reason) == (save_protocol.REFUSED, "args_unported")
            arguments = {"collection": SHELF, "held": first, "why": WHY}
            said = await server.call_tool("manage_memory", {"operation": "records.discard", "arguments": arguments}, raise_on_error=False)
            assert said.structured_content["error"]["code"] == "HELD_NOT_FOUND"

            # Two at the same time: one is made, and the other finds nothing.
            begin = threading.Barrier(2)

            def at_once() -> save_protocol.SaveReply:
                begin.wait()
                return throw(vault_root, client, store, second)

            both = await asyncio.gather(asyncio.to_thread(at_once), asyncio.to_thread(at_once))
            assert sorted(each.status for each in both) == sorted([save_protocol.SAVED, save_protocol.REFUSED])

            # Python takes the pages of both away, and leaves the third one.
            await call(server, "add_record", {"collection": SHELF, "why": WHY, "item": {"plant": "Thyme", "pots": 2}})
            await asyncio.to_thread(saves.until, lambda: not any((vault_root / files[held]).exists() for held in (first, second)), 60)
            assert (vault_root / files[third]).is_file() and {*kept(store)} == {third}
            seen = await call(server, "record_memory", {"action": "inspect", "collection": SHELF})
            assert first not in json.dumps(seen) and second not in json.dumps(seen)
            rows = (await call(server, "query_records", {"collection": SHELF}))["rows"]
            assert [(row["plant"], row["pots"]) for row in rows] == [("Thyme", 2)]

    asyncio.run(run())
    with closing(sqlite3.connect(store[0])) as conn:
        conn.row_factory = sqlite3.Row
        chain.verify_store_chain(conn)
        history.verify(conn, "00000000-0000-4000-8000-0000000000d0")


#: The cases of `write_conformance.cases_discard`, in which every discard but the refused ones is the engine's.
DOOR = [name for name in BY_ID if name.startswith("change_records/discard_")]


@pytest.fixture
def own_environment(monkeypatch) -> None:
    """The comparison makes its own environment. What the tests of this repository set for theirs hides a vault's layout."""
    kept = {served.BINARY, "EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_MEDIA_EXTRACTION"}
    for name in [name for name in os.environ if name.startswith("EVERMATTER_") and name not in kept]:
        monkeypatch.delenv(name)


@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
@pytest.mark.parametrize("layout", fixtures.LAYOUTS)
def test_the_door_answers_a_discard_as_python_does(tmp_path: Path, layout: str, capsys, own_environment):
    """Catches a table, a file, a log line or a field of an answer that differs behind the public door, a page that stays
    in the vault, and a next save or read that goes wrong. Each case compares them all after every step."""
    chosen = [part for name in DOOR for part in ("--case", name)]
    assert len(DOOR) == 5
    assert cli.main(["--candidate", "served", *chosen, "--layout", layout, "--out", str(tmp_path)]) == 0, "\n".join(capsys.readouterr())
    board = json.loads((tmp_path / "conformance.json").read_text(encoding="utf-8"))
    assert (board["different"], board["broken"]) == (0, [])
    assert board["layouts"][layout]["commits"]["core"] > 0
    # A discard of what is gone, for no reason or for one that is too long is Python's to word.
    steps = [step for file in tmp_path.rglob("candidate.pickle") for step in pickle.loads(file.read_bytes())["steps"]]
    made = {(step["at"][0].partition("discard_")[2], step["at"][1]): step["python_made"] for step in steps if step["tool"] == "manage_memory"}
    assert made == {("new_row", 1): None, ("change", 2): None, ("one_of_two", 2): None, ("twice", 1): None, ("twice", 4): None,
                    ("reason", 3): None, ("reason", 6): None,
                    ("twice", 2): "args_unported", ("reason", 1): "args_unported", ("reason", 2): "args_unported"}
    # The daily audit judges each discard of the engine, and finds no fault in one.
    (audit,) = board["audits"].values()
    assert audit["commands"]["change_records"]["rows"]["checked"] == 7, audit
    assert not [found for found in audit["commands"].values() if found["rows"]["classes"]], audit


@pytest.mark.skipif(served.BINARY not in os.environ, reason=f"{served.BINARY} names no engine")
def test_the_engine_makes_the_drawn_discards(tmp_path: Path, own_environment):
    """Catches a drawer whose refused row Python does not keep, so that no night compares a discard of the engine. The
    drawer finds its notes in a folder that the invented vault has in the nested layout alone."""
    layout = fixtures.NESTED
    built = tmp_path / "built"
    cli._child(["--work", str(built), "--build", OPEN, "--layout", layout], tmp_path / "build.log", "0")  # noqa: SLF001
    vault, state = built / "vault", built / "state"
    copied = cli._copy_store(vault, state)  # noqa: SLF001
    draws = [drawn._Draw(copied, 7) for _ in range(2)]  # noqa: SLF001
    first, again = ([draw.refused_row(number) for number in range(1000, 1004)] for draw in draws)
    assert first == again and drawn._Draw.refused_row in drawn._ROUND  # noqa: SLF001
    file = tmp_path / "cases.jsonl"
    file.write_text("".join(json.dumps({"id": f"manage_memory/{number}", "steps": steps}) + "\n" for number, steps in enumerate(first)),
                    encoding="utf-8")
    run = cli.run_copy(["--saves", str(file)], vault, state, tmp_path, check=True, layout=layout, candidate=cli.SERVED)
    discards = [step for step in run.steps if step.at != OPENING and step.tool == "manage_memory"]
    assert not run.broken and len(discards) == len(first), run.broken
    assert [(step.at, step.diffs) for step in run.steps if step.diffs] == []
    assert [step.python_made for step in discards] == [None] * len(first)


def test_the_service_makes_one_discard_of_a_call_that_comes_twice(service: Service):  # noqa: F811
    """Catches a discard that is made again for the same key, for the same id or beside another one, one that is lost with
    its core, a page that is still there when the answer comes, and an answer that differs from Python's in any of them."""
    title, numbers = "Invented berths of seeds", itertools.count(1)

    def add(plant: str, pots: Any, **more: Any) -> dict[str, Any]:
        return service.mcp("add_record", {
            "collection": title, "why": WHY, "item": {"plant": plant, "pots": pots}, **more}, service.owner)

    def is_served() -> bool:
        """Whether the core saves a row: a collection that was just made takes a while."""
        made = _made(service, "add_record")["core"]
        said = add(f"Basil {next(numbers)}", 1)
        if "queued_write" in said:
            _until_none_waits(service)
        return _made(service, "add_record")["core"] > made

    def page_of(plant: str) -> Path | None:
        """The page on which Python shows the refused row."""
        for page in (service.root / "vault").rglob("*.md"):
            text = page.read_text(encoding="utf-8")
            if "type: held-record" in text and f'"{plant}"' in text:
                return page
        return None

    def is_kept(plant: str) -> bool:
        """Whether Python keeps the row that it refuses. A busy service keeps the call itself, and then no row."""
        if page_of(plant) is None and "queued_write" in add(plant, "many"):
            _until_none_waits(service)
        return page_of(plant) is not None

    def away(held: str, key: str | None = None) -> dict[str, Any]:
        for _ in range(20):
            said = service.mcp("manage_memory", {"operation": "records.discard", "arguments": {
                "collection": title, "held": held, "why": WHY}}, service.owner, key=key)
            if not said.get("error", {}).get("retryable"):
                break
            time.sleep(0.5)
        return said

    def told(said: dict[str, Any], held: str) -> str:
        """What the answer says of the discard. Beside it a busy service tells of its other saves."""
        names = ("operation", "outcome", "collection_id", "held_id", "paths", "replayed", "error")
        kept = {name: said[name] for name in names if name in said}
        return json.dumps(kept, sort_keys=True).replace(held, "HELD")

    def answers(writer: str) -> list[str]:
        held = []
        for number in range(3):
            service.until(lambda: is_kept(f"{writer} {number}"), 60)  # noqa: B023 - it is called in this turn alone
            held.append(page_of(f"{writer} {number}").stem)
        time.sleep(1)  # the page is acknowledged in a commit after it stands
        found = []
        for key in (f"{writer}-key", f"{writer}-key", None):  # one request twice, and another one
            found.append(told(away(held[0], key), held[0]))
            assert not page_of(f"{writer} 0"), (writer, key)
        with ThreadPoolExecutor(2) as two:
            found += sorted(told(said, held[1]) for said in two.map(away, [held[1]] * 2))
        if writer == "core":
            (service.root / "fault").write_text("lost")
        found.append(told(away(held[2]), held[2]))
        found.append(str([row["plant"] for row in service.mcp("query_records", {"collection": title}, service.owner)["rows"]]))
        return found

    _on_core(service, service.pages[0])
    assert "error" not in add("Basil", 1, new_collection={"natural_key": ["plant"]})
    service.until(is_served, 60)
    before = _made(service, "change_records")
    ours = answers("core")
    now = _made(service, "change_records") - before
    assert now["core"] == 3, now
    service.running(**{**ON, f"{save_route.SETTING_PREFIX}CHANGE_RECORDS": "off"})
    theirs = answers("python")
    assert ours == theirs, "\n".join(f"{mine}\n{other}" for mine, other in zip(ours, theirs, strict=True) if mine != other)
    assert "replayed" in ours[1] and "HELD_NOT_FOUND" in ours[2]
    # The service takes the same call at the same time for one, and the core made three discards of these six calls.
    assert all('"outcome": "discarded"' in said for said in (ours[0], ours[1], *ours[3:6])), ours
    assert not (service.root / "fault").exists()
