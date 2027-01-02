"""A second writer comes between the plan of a save of a row and its commit, and the engine must store what Python stores.

The engine decides on a snapshot. Inside its transaction it finds the store moved on, and decides again on the new
store, but with the state that Python gave it before the other writer came (`save/txn.rs`, `anew`). Each call here is
made that way: the state is read first, then the other writer commits, and then Python makes the call. The engine gets
the old state, the store and the files as Python's own transaction found them, and Python's clock and ids. Every table
and the answer must be equal, or the engine must refuse. A second capture is the store before the other writer came: a
save that the engine refuses there never reaches its transaction, and is counted as refused.

Inside its transaction the engine asks the worker whether the save still stands: the answer is another digest once the
policy changed, or once `save_state_records.watch` finds something changed that no commit moves with. The driver of
`record/proof.rs` has no such question, so `Between.ask` asks both itself. `test_save_route.py` holds the question.

Run it with ``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_record_overtaken.py``.
``OVERTAKEN_SEEDS=0:40`` and ``OVERTAKEN_CALLS`` make a longer run.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import os
import random
import re
import shutil
import sqlite3
import threading
from collections import Counter
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import test_record_create as creates
import test_record_fields as added_fields
import test_record_save_calls as calls
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_note_plans import binary  # noqa: F401
from test_query_records_parity import PUBLIC
from test_read_engine import built_engine  # noqa: F401
from test_read_page_parity import save, vault_root  # noqa: F401
from test_record_saves import _given, difference
from test_record_saves import tool as door

from evermatter import (
    capabilities,
    envelope,
    init,
    prominence,
    read_engine_client,
    save_state_records,
    writer_lease,
)
from evermatter.cli_ops import OpError
from evermatter.collection_store import (
    admission,
    capability,
    chain,
    history,
    views,
    writer,
)
from evermatter.vault_store import media, write
from evermatter.vault_store.write import Origin, PageDelete, PageMove, StoreChange

pytestmark = pytest.mark.timeout(1800)

WHY = "An invented second hand."
Work = Callable[[], Awaitable[None]]


class Between(calls.Both):
    """Python's server on one vault, and each call as the engine finds it once another writer came between."""

    def __init__(self, root: Path, held: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root, self.held, self.server = root, held, None
        self.below = "Knowledge Base/" if (root / "Knowledge Base").exists() else ""
        self.records, self.plans = f"{self.below}Records", f"{self.below}Planning"
        self.calls: list[tuple[str, str, dict[str, Any], Any]] = []
        #: The calls that the worker gives up between their plan and their commit, and what the other writer did, by call.
        self.moved: dict[str, str] = {}
        self.said: dict[str, str] = {}
        self._now: dict[str, Any] = {}
        now, publish, terminal = self._now, views.PublicationBatch.publish, writer_lease.committed_terminal
        preparing, finishing = admission._prepare_new, admission._finish_routine  # noqa: SLF001
        self.clock = added_fields._Clock()  # noqa: SLF001

        def begun(leaf: Any) -> Any:
            def asked(writing: Any, *args: Any, **named: Any) -> Any:
                # The first transaction of the call. A call that adds fields has two.
                if "name" in now and "thread" not in now and writing.connection.in_transaction:
                    now["thread"] = threading.get_ident()
                    self.keep(now["name"])
                return leaf(writing, *args, **named)
            return asked

        def publishing(batch: Any) -> Any:
            if "name" in now and now.get("thread") == threading.get_ident() and batch.committed:
                self.copy(f"{now['name']}.after")
            return publish(batch)

        def prepare(*args: Any, **named: Any) -> Any:
            if "name" in now:
                self.keep(now["name"])
            return preparing(*args, **named)

        def finish(*args: Any, **named: Any) -> Any:
            if "name" in now:
                self.copy(f"{now['name']}.after")
                now["creates"] = True
            return finishing(*args, **named)

        def answering(*args: Any, **named: Any) -> Any:
            made = terminal(*args, **named)
            if "name" in now:
                now["terminal"] = json.loads(json.dumps(made))
            return made

        monkeypatch.setattr(views.PublicationBatch, "publish", publishing)
        for name in ("_identity", "_identified_collection"):
            monkeypatch.setattr(writer.CollectionWriter, name, begun(getattr(writer.CollectionWriter, name)))
        monkeypatch.setattr(admission, "_prepare_new", prepare)
        monkeypatch.setattr(admission, "_finish_routine", finish)
        monkeypatch.setattr(writer_lease, "committed_terminal", answering)
        monkeypatch.setattr(writer, "dt", self.clock)  # the two transactions of one call have one time

    def keep(self, name: str) -> None:
        self.copy(f"{name}.sqlite")
        kept = self.held / f"{name}.files"
        shutil.rmtree(kept, ignore_errors=True)
        with contextlib.suppress(shutil.Error):  # a temporary file of the projector may be gone before its turn
            shutil.copytree(self.root, kept, ignore=shutil.ignore_patterns("*.sqlite*"))

    def stamp(self) -> Any:
        """What the store has committed, the files beside it and the settings: what somebody else can have moved."""
        files = [(path.as_posix(), path.stat().st_mtime_ns) for path in sorted(self.root.rglob("*.md"))]
        store = [self.rows("SELECT value FROM store_meta WHERE key='commit_seq'"), self.rows("SELECT revision FROM store_mode")]
        return store, files, envelope.active()

    async def quiet(self) -> None:
        """Until the views are published. A call on a collection whose page is not there yet is Python's."""
        waiting = ("SELECT 1 FROM projection_state WHERE state!='current' AND kind!='log'", "SELECT 1 FROM store_derivation_queue")
        for _ in range(200):
            if not any(self.rows(f"{query} LIMIT 1") for query in waiting):
                break
            await asyncio.sleep(0.02)
        await self.projected()

    async def projected(self) -> None:
        """Until the files of the pages are written, which the service does beside a save and not in it."""
        for _ in range(100):
            # A page whose file somebody changed waits for its owner, and not for the service.
            if not self.rows("SELECT 1 FROM store_projection_queue WHERE path NOT IN (SELECT path FROM store_held) "
                             "AND coalesce(from_path,'') NOT IN (SELECT path FROM store_held) LIMIT 1"):
                return
            await asyncio.sleep(0.02)

    async def ask(self, tool: str, args: dict[str, Any], meanwhile: Work | None = None, said: str = "nobody") -> dict[str, Any] | None:
        """Make the call through Python after ``meanwhile``, and keep it for the engine as it would find it."""
        name = f"{len(self.calls):04}"
        self.keep(f"{name}-plan")
        with capabilities.active_surface(PUBLIC):
            stands = await asyncio.to_thread(save_state_records.watch, self.root, args)
            state = await asyncio.to_thread(save_state_records.state, self.root, plans="plan_item" in tool, call=args)
        digest = await asyncio.to_thread(read_engine_client.governance_digest, self.root)
        if meanwhile is not None:
            before = self.stamp()
            await meanwhile()
            await self.projected()
            said += "" if self.stamp() != before else " [in vain]"
        if digest != await asyncio.to_thread(read_engine_client.governance_digest, self.root):
            self.moved[name] = "policy_change"
        with capabilities.active_surface(PUBLIC):
            await asyncio.to_thread(stands.look_again)  # as the route does, right before it asks the engine
            if not await asyncio.to_thread(stands):
                self.moved[name] = "change_beside_the_store"
        self.keep(name)
        self.clock.at = dt.datetime.now(dt.UTC).replace(microsecond=0)
        self._now.update(name=name)
        result = await self.server.call_tool(door(tool), args, raise_on_error=False)
        now = dict(self._now)
        self._now.clear()
        at, self.clock.at = self.clock.at, None
        after, made = self.held / f"{name}.after", now.get("terminal")
        is_saved = made is not None and after.exists() and made["leaf_result"].get("outcome") == "committed"
        if not is_saved:
            given = {**_given(after, None, None), "at_ns": int(at.timestamp()) * 10**9, "day": at.date().isoformat()}
        elif now.get("creates"):
            given = creates._given(after, made)  # noqa: SLF001
        elif "added_fields" in made["leaf_result"]:
            given = added_fields._given(after, made)  # noqa: SLF001
        else:
            given = _given(after, made, args.get("held"))
        spare = [f"{number:08x}" * 4 for number in range(0xA0, 0xB0)]  # a transition takes the first part of an id
        for each, ids in ((name, given["ids"]), (f"{name}-plan", spare)):
            stated = {**state, "record": {**state["record"], "vault": str(self.held / f"{each}.files")}}
            (self.held / f"{each}.json").write_text(json.dumps(
                {"tool": tool, "args": args, "state": stated, "given": {**given, "ids": ids}}, ensure_ascii=False), encoding="utf-8")
        self.calls.append((tool, name, args, (result.structured_content, made if is_saved else None)))
        self.said[name] = said
        return made["leaf_result"] if is_saved else None

    def judged(self, driver: str) -> list[calls.Asked]:
        """`answers`, where a save that the engine would not have planned, or that the worker gives up, counts as refused."""
        found = self.answers(driver, is_built=False)
        for at, (asked, (_, name, _, _)) in enumerate(zip(found, self.calls, strict=True)):
            planned = json.loads((self.held / f"{name}-plan.made").read_text(encoding="utf-8"))
            reason = self.moved.get(name) or planned.get("refused")
            if reason is not None:
                found[at] = asked._replace(made={"refused": reason}, wrong="")
            elif asked.wrong:
                # Python can also have saved, but by a way that is not this one, such as into a collection of files.
                wrong = asked.wrong
                if not asked.is_saved and "error" not in (asked.reply or {}):
                    wrong = f"Python saved elsewhere what the engine saved here: {json.dumps(asked.reply)[:600]}"
                found[at] = asked._replace(wrong=f"[{name}] meanwhile: {self.said[name]}\n{wrong}")
        return found

    def _difference(self, name: str, python: dict[str, Any], ours: dict[str, Any], is_built: bool) -> str:
        if "created_collection" not in python["leaf_result"]:
            python["leaf_result"].setdefault("warnings", [])
            if python["leaf_result"]["operation"] == "retract":  # nobody advises on it, and both say so by saying nothing
                assert "_worker_advice_unavailable" not in ours
                ours = {**ours, "_worker_advice_unavailable": None}
            return super()._difference(name, python, ours, is_built)
        leaf, ended, own = python["leaf_result"], self.held / f"{name}.after", self.held / f"{name}.sqlite"
        ours.pop("_worker_advice_unavailable")
        left = [each for each in leaf.pop("warnings", []) if not each.startswith("RELATED_PAGES")]
        python["warnings_count"] = len(left)
        leaf |= {"warnings": left} if left else {}
        lines = [difference(ended, own)]
        if json.dumps(python) != json.dumps(ours):
            lines += [f"python: {json.dumps(python)}", f"engine: {json.dumps(ours)}"]
        with contextlib.closing(sqlite3.connect(own)) as conn:
            conn.row_factory = sqlite3.Row
            chain.verify_store_chain(conn)
            history.verify(conn, leaf["collection_id"])
        return "\n".join(line for line in lines if line)

    # What another writer does.

    async def tool(self, name: str, **args: Any) -> Any:
        return (await self.server.call_tool(*calls.public_call(name, args), raise_on_error=False)).structured_content

    async def page(self, name: str, text: str, *, file_only: bool = False) -> None:
        path = f"{self.below}{name}.md"
        if file_only:
            (self.root / path).parent.mkdir(parents=True, exist_ok=True)
            (self.root / path).write_text(text, encoding="utf-8")
        else:
            await self.stored(lambda: save(self.root, path, text))

    async def stored(self, work: Callable[[], None]) -> None:
        """A write by the store's own path, again while a slow machine renews its lease."""
        for left in reversed(range(20)):
            try:
                return await asyncio.to_thread(work)
            except OpError as error:
                if error.code != "COLLECTION_STORE_BUSY" or not left:
                    raise
            await asyncio.sleep(0.5)

    async def change(self, **parts: Any) -> None:
        """A commit of pages by a process that asks no tool."""
        def commit() -> None:
            from evermatter.collection_store import preview

            write.commit(preview.bound_writer(self.root), StoreChange(Origin.GOVERNED, "another writer", **parts))

        await self.stored(lambda: media.on_store_thread(self.root, commit))

    async def revise(self, title: str, change: Callable[[str], str]) -> None:
        """Another manifest of the collection, through the tool of its family."""
        (cid, version, text, planning, path), = self.rows(
            "SELECT c.collection_id,c.manifest_version,m.manifest_text,c.type_name,c.manifest_path FROM collections c "
            "JOIN collection_manifests m USING(collection_id,manifest_version) WHERE c.manifest_path LIKE '%/'||?||'/_collection.md'", title)
        family = "plan_memory" if path.startswith(self.plans) else "record_memory"
        checked = await self.tool(family, action="validate", collection=title, manifest_text=change(text))
        guards = checked.get("lifecycle_guards")
        if guards:
            await self.tool(family, action="revise", collection=title, manifest_text=change(text), why=WHY, **guards)


@pytest.fixture(params=["nested", "root"])
def between(request, monkeypatch, tmp_path) -> Between:
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    root = request.getfixturevalue("vault_root")
    monkeypatch.setattr(
        capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1, capability.COLLECTION_VIEWS_V1})
    held = tmp_path / "saves"
    held.mkdir()
    return Between(root, held, monkeypatch)


# --- the generator --------------------------------------------------------------------------------

LEDGER, SHELF = "Quay ledger", "Slipway plan"
LEDGER_ID, SHELF_ID = "00000000-0000-4000-8000-000000000201", "00000000-0000-4000-8000-000000000202"
AGREED = {"commitment": "committed", "horizon": "quarter"}
VESSELS = ["Heron barge", "Zebra barge", "\u00c9tude pilot", "E\u0301tude pilot", "\u6e2f\u53e3 lighter", "heron barge"]
PAGES = ["Lamp notes", "Tar notes", "\u00c9tude quay", "Rope notes", "Bell notes", "No page yet"]
TEXTS = ["Laid up.", "", "a: b", "yes", "012", "two\nlines", "x" * 2500, "\u05e9\u05dc\u05d5\u05dd dock"]
#: `extra` is the part of the ledger's header that a story draws.
TOTALS = ("rollups:\n  by_day: {bucket: day, timestamp: seen, values: {tons: [count, sum, min, max, latest]}}\n"
          "  by_week: {bucket: week, timestamp: seen, group_by: [crew], values: {tons: [sum]}}\n")
EXTRAS = {"nothing": "", "dates": "dated: {due: seen}\n", "totals": TOTALS, "class": "sensitivity: [health]\n"}
#: Titles that differ in case, in their normal form, or in a sign that a folder's name drops.
TITLES = [("Buoy checks", "buoy CHECKS"), ("\u00c9tude log", "E\u0301tude log"), ("Net store", "Net store?"), ("Rope book", "Rope book"),
          ("Tar: stock", "Tar stock"), ("\ufb01n marks", "fin marks"), ("Oil list", "Oil  list"), ("Pier walks", "Pier walks.")]


def by_path(folder: str, title: str) -> str:
    return f"{folder}/{title}/_collection.md"


class Story:
    """A vault, calls and what the other writer does in the middle of each, from one seed."""

    def __init__(self, both: Between, seed: int) -> None:
        self.both, self.draw = both, random.Random(seed)
        self.spelling = random.Random(seed)  # of its own, so that a story stays the same
        self.number, self.titles = 0, list(TITLES)
        self.pages: dict[str, tuple[str, str]] = {}  # the name of a page's file, by its title, with its id
        self.held: list[tuple[str, dict[str, Any], str]] = []  # the calls that Python refused and keeps, each with its id
        self.last: tuple[str, dict[str, Any], str] = ("", {}, "")  # the one of them that the call goes on from

    def chance(self, part: float) -> bool:
        return self.draw.random() < part

    def next(self) -> int:
        self.number += 1
        return self.number

    def note(self, title: str, uid: str | None, more: str = "") -> str:
        known = f"exomem_id: {uid}\n" if uid else ""
        return f"---\ntype: insight\n{known}title: {title}\n{more}---\n# {title}\n\n## Berths\n\nNine, says {self.next()}.\n"

    async def build(self) -> None:
        both, draw = self.both, self.draw
        for title in PAGES[:-1]:
            uid = f"00000000-0000-4000-8000-00000000a{self.next():03x}"
            self.pages[title] = (f"Notes/Insights/{title}", uid)
            await both.page(f"Notes/Insights/{title}", self.note(title, uid))
        self.links = self.chance(0.6)
        fields = {"vessel": "{type: string, required: true}", "crew": "{type: integer}", "tons": "{type: number}", "seen": "{type: date}",
                  "note": "{type: string}", **({"home": "{type: link}", "routes": "{type: array, items: {type: link}}",
                  "sensitivity": "{type: array, items: {type: string}}"} if self.links else {})}
        self.extra = draw.choice(list(EXTRAS))
        await both.create(LEDGER, calls.manifest(1, LEDGER, fields, key="vessel", more=EXTRAS[self.extra]))
        plan = {**calls.CORE, "due": "{type: date}", "results": "{type: array, items: {type: link}}",
                **({"window_start": "{type: date}"} if self.chance(0.3) else {})}
        await both.create(SHELF, calls.manifest(2, SHELF, plan, plan=True, more="dated: {due: due}\n" if self.chance(0.5) else ""), plan=True)
        for vessel in VESSELS[:2]:
            await self.other_row(vessel)
        await self.other_plan(kind="outcome", status="active", **AGREED)

    # The other writer.

    def values(self) -> dict[str, Any]:
        draw = self.draw
        made = {"crew": draw.randrange(9), "tons": draw.choice([0.1, 0.2, 3, 1e3, -2.5]), "seen": f"2026-03-{draw.randrange(1, 15):02}",
                "note": draw.choice(TEXTS)}
        if self.links:
            made |= {"home": self.link(), "routes": [self.link() for _ in range(draw.randrange(3))]}
            made |= {"sensitivity": ["health"]} if self.chance(0.1) else {}
        names = draw.sample(list(made), draw.randrange(1, len(made) + 1))
        return {name: made[name] for name in names}

    def link(self) -> str:
        draw = self.draw
        title = draw.choice(PAGES)
        path, uid = self.pages.get(title, (f"Notes/Insights/{title}", None))
        forms = [title, f"[[{title}]]", f"[[{path}]]", f"{self.both.below}{path}.md"]
        return draw.choice([*forms, *([f"evermatter://memory/{uid}"] if uid else [])])

    async def other_row(self, vessel: str, **values: Any) -> None:
        await self.both.tool("record_memory", action="append", collection=LEDGER, item={"vessel": vessel, **values}, why=WHY)

    async def other_plan(self, **values: Any) -> None:
        await self.both.tool("plan_memory", action="add", collection=SHELF, item={"title": f"Aim {self.next()}", **values}, why=WHY)

    def spelled(self, args: dict[str, Any]) -> dict[str, Any]:
        """The call with its collection by title, path or id. Only the first rests on the collections that are kept in files."""
        given = args.get("arguments", args)
        folder, uid = (self.both.plans, SHELF_ID) if given["collection"] == SHELF else (self.both.records, LEDGER_ID)
        named = {**given, "collection": self.spelling.choice(
            [given["collection"], by_path(folder, given["collection"]), uid, f"evermatter://memory/{uid}"])}
        return {**args, "arguments": named} if "arguments" in args else named

    def rows(self, collection: str) -> list[str]:
        return [key for (key,) in self.both.rows("SELECT item_key FROM items WHERE collection_id=? ORDER BY row_id", collection)]

    async def edit(self, key: str, **changes: Any) -> None:
        await self.both.tool("edit_record", collection=LEDGER, record=self.both.id_of(key), changes=changes, why=WHY)

    async def retract(self, key: str) -> None:
        await self.both.tool("record_memory", action="retract", collection=LEDGER, item_id=self.both.id_of(key), why=WHY)

    def named(self, key: str) -> str:
        """The vessel of a row, which is the first part of its key. A row that was retracted has no key any more."""
        ((text,),) = self.both.rows("SELECT natural_key FROM item_rows WHERE item_key=?", key)
        return str(json.loads(text)[1][0][1]) if text else VESSELS[0]

    def value(self, key: str, field: str) -> Any:
        with contextlib.closing(self.both.store()) as conn:
            conn.row_factory = sqlite3.Row
            row, version = conn.execute("SELECT row_id,row_version FROM item_rows WHERE item_key=?", (key,)).fetchone()
            return writer.typed_storage.version_values(conn, row, version)[0].get(field)

    def about(self, args: dict[str, Any]) -> tuple[str, Work]:
        """What the other writer does to what the call names: its row, its page, its field, or something beside it."""
        draw, both, item = self.draw, self.both, args.get("item") or args.get("changes") or {}
        is_plan = args["collection"] == SHELF
        found: list[tuple[str, Work]] = []

        def add(said: str, work: Work) -> None:
            found.append((said, work))

        key = args.pop("_key", None)
        vessel = item.get("vessel") or (self.named(key) if key and not is_plan else None)
        if held := args.get("held"):
            tool, first, _ = self.last
            field = "item" if tool == "add_record" else "changes"
            add("goes on from the held row", lambda: both.tool(tool, **{**first, field: {**item, "crew": 8}, "held": held}))
            add("gives the held row up", lambda: both.tool("record_memory", action="discard", collection=LEDGER, held=held, why=WHY))
            found += found[-2:] * 3
        if not is_plan:
            other = draw.choice(VESSELS)
            values = self.values()
            add(f"adds {other}", lambda: self.other_row(other, **values))
            if vessel and key is None:
                add("adds the same key", lambda: self.other_row(vessel, crew=1))
                async def came_and_went() -> None:
                    await self.other_row(vessel, crew=7, note="Another hand.")
                    for each in self.rows(LEDGER_ID)[-1:]:
                        await self.retract(each)
                add("adds the same key and takes it back", came_and_went)
            if key:
                add("edits the row", lambda: self.edit(key, crew=draw.randrange(20, 90)))
                add("takes the row back", lambda: self.retract(key))
                async def again() -> None:
                    name = self.named(key)
                    await self.retract(key)
                    await self.other_row(name, crew=5)
                add("takes the row back and brings it again", again)
                add("edits the row to another key", lambda: self.edit(key, vessel=f"Moved barge {self.next()}"))
            for name in (args.get("options") or {}).get("new_fields") or []:
                kind = draw.choice(["string", "number", "date"])
                add(f"adds the field {name} as {kind}", lambda name=name, kind=kind: both.revise(
                    LEDGER, lambda text: text.replace("  fields:\n", f"  fields:\n    {name}: {{type: {kind}}}\n", 1)))
                add("adds the same field with a row", lambda name=name: both.tool(
                    "add_record", collection=LEDGER, item={"vessel": f"Field barge {self.next()}", name: "x"}, options={"new_fields": [name]}, why=WHY))
            fresh = f"other_{self.next()}"
            add("adds another field with a row", lambda: both.tool(
                "add_record", collection=LEDGER, item={"vessel": f"Field barge {self.next()}", fresh: 1}, options={"new_fields": [fresh]}, why=WHY))
            for said, old, new in (
                ("takes the crew as text", "crew: {type: integer}", "crew: {type: string}"),
                ("makes the crew required", "crew: {type: integer}", "crew: {type: integer, required: true}"),
                ("keys the rows by crew too", "natural_key: [vessel]", "natural_key: [vessel, crew]"),
                ("dates the rows", "item_schema:", "dated: {due: seen}\nitem_schema:"),
                ("dates the rows otherwise", "dated: {due: seen}", "dated: {starts: seen}"),
                ("adds totals", "item_schema:", f"{TOTALS}item_schema:"),
                ("adds a class", "item_schema:", "sensitivity: [financial]\nitem_schema:"),
                ("archives the collection", "lifecycle: active", "lifecycle: archived"),
                ("drops the tons", "    tons: {type: number}\n", ""),
            ):
                add(said, lambda old=old, new=new: both.revise(LEDGER, lambda text: text.replace(old, new, 1)))
        else:
            add("adds an item", lambda: self.other_plan(kind="outcome", status="active", **AGREED))
            if "title" in item:
                add("adds the same title", lambda: both.tool("plan_memory", action="add", collection=SHELF, item={"title": item["title"]}, why=WHY))
            above = str(item.get("parent", "")).rpartition("/")[2]
            for said, each in (("the item", key), ("its parent", above)):
                if each in self.rows(SHELF_ID):
                    for name, change in (("priority", {"priority": draw.choice(["high", "low"])}), ("lifecycle", {"lifecycle": "archived"}),
                                         ("kind", {"kind": "area"}), ("title", {"title": f"Other aim {self.next()}"})):
                        add(f"changes the {name} of {said}", lambda each=each, change=change: both.tool(
                            "edit_plan_item", collection=SHELF, plan_item=both.id_of(each), changes=change, why=WHY))
                    add(f"completes {said}", lambda each=each: both.tool(
                        "edit_plan_item", collection=SHELF, plan_item=both.id_of(each), status="completed", why=WHY))
            add("adds the windows", lambda: both.tool("add_plan_item", collection=SHELF, item={
                "title": f"Window aim {self.next()}", "window_start": "2026-05-01", "window_end": "2026-05-02"}, why=WHY))
            add("adds a start that is a text", lambda: both.revise(SHELF, lambda text: text.replace(
                "  fields:\n", "  fields:\n    window_start: {type: string}\n", 1) if "window_start" not in text else text))
            add("adds an end", lambda: both.revise(SHELF, lambda text: text.replace(
                "  fields:\n", "  fields:\n    window_end: {type: date}\n", 1) if "window_end" not in text else text))
        said_links = json.dumps(item, ensure_ascii=False)
        for title in PAGES:
            if title not in said_links and self.pages.get(title, ("", "-"))[1] not in said_links:
                continue
            for name, work in self.of_page(title):
                found += [(f"{name} ({title})", work)] * 2
        said, work = draw.choice(found)
        if self.chance(0.12):
            second, more = draw.choice(found)

            async def two() -> None:
                await work()
                await more()
            return f"{said}; {second}", two
        return said, work

    def of_page(self, title: str) -> list[tuple[str, Work]]:
        """What the other writer does to the page of this title, through the store or through its file alone."""
        both = self.both
        path, uid = self.pages.get(title, (f"Notes/Insights/{title}", None))
        full = f"{both.below}{path}.md"
        fresh = f"00000000-0000-4000-8000-00000000b{self.next():03x}"
        found: list[tuple[str, Work]] = []

        async def also(name: str, text: str, is_file: bool) -> None:
            await both.page(name, text, file_only=is_file)

        for how in (False, True):
            by = " in a file" if how else ""
            found += [
                (f"a second page gets the title{by}", lambda how=how: also(f"Notes/Insights/Second {self.next()}", self.note(title, fresh), how)),
                (f"a second page gets the title as alias{by}", lambda how=how: also(
                    f"Notes/Insights/Second {self.next()}", self.note(f"Alias page {self.next()}", fresh, f"aliases: ['{title}']\n"), how)),
                (f"a file elsewhere gets the name{by}", lambda how=how: also(f"Notes/Patterns/{title}", self.note(f"Name page {self.next()}", fresh), how)),
            ]
            if uid:
                found += [
                    (f"the page gets another title{by}", lambda how=how: also(path, self.note(f"Other title {self.next()}", uid), how)),
                    (f"the page gets another id{by}", lambda how=how: also(path, self.note(title, fresh), how)),
                    (f"the page loses its id{by}", lambda how=how: also(path, self.note(title, None), how)),
                    (f"the page is replaced{by}", lambda how=how: also(path, self.note(title, uid, "status: superseded\nsuperseded_by: '[[Bell notes]]'\n"), how)),
                    (f"a second page gets the id{by}", lambda how=how: also(f"Notes/Insights/Second {self.next()}", self.note(f"Id page {self.next()}", uid), how)),
                ]
        if uid:
            async def erase() -> None:
                (both.root / full).unlink(missing_ok=True)

            async def moved_file() -> None:
                if (both.root / full).exists():
                    (both.root / full).rename((both.root / full).with_name(f"Moved {self.next()}.md"))

            async def trash() -> None:
                await both.tool("manage_memory", operation="pages.delete", arguments={"path": full, "confirm": True, "force_orphan": True})
            found += [
                ("the page moves", lambda: both.change(moves=(PageMove(full, f"{both.below}Notes/Insights/Moved {self.next()}.md"),))),
                ("the page moves to another folder", lambda: both.change(moves=(PageMove(full, f"{both.below}Notes/Patterns/{title}.md"),))),
                ("the page goes", lambda: both.change(deletes=(PageDelete(full),))),
                ("the file goes", erase), ("the file moves", moved_file), ("the page is deleted by the tool", trash),
            ]
        return found

    async def mend(self) -> None:
        """Bring back each page that the other writer changed, so that later calls find pages again, and the ledger's layout."""
        for title, (path, uid) in self.pages.items():
            text = self.note(title, uid)
            await self.both.page(path, text)
            await self.both.quiet()
            # The projector leaves a file alone that somebody else changed.
            await self.both.page(path, text, file_only=True)
        gone = [PageDelete(path) for (path,) in self.both.rows(
            "SELECT path FROM store_pages WHERE path LIKE '%/Second %' OR path LIKE '%/Moved %' OR path LIKE '%/Patterns/%'")]
        if gone:
            await self.both.change(deletes=tuple(gone))
        for folder in ("Notes/Insights", "Notes/Patterns"):
            for file in (self.both.root / self.both.below / folder).glob("*.md"):
                if file.name.startswith(("Second ", "Moved ")) or folder.endswith("Patterns"):
                    file.unlink(missing_ok=True)

    # The calls.

    def ledger_call(self) -> tuple[str, dict[str, Any]]:
        draw, rows = self.draw, self.rows(LEDGER_ID)
        turn = draw.random()
        args: dict[str, Any] = {"collection": LEDGER, "why": WHY}
        if self.held and self.chance(0.5):
            self.last = tool, first, held = self.held.pop()
            key = {"_key": first["_key"]} if "_key" in first else {}
            first.pop("_key", None)
            return tool, {**first, "item" if tool == "add_record" else "changes": {"crew": draw.randrange(9), **({"note": "Mended."} if self.chance(0.5) else {})},
                          "held": held, **key}
        when = {"effective_at": draw.choice(["2026-03-01", "2026-03-05T10:00:00Z", dt.datetime.now(dt.UTC).date().isoformat()])} if self.chance(0.15) else {}
        if turn < 0.45 or not rows:
            free = [name for name in VESSELS if name not in {self.named(key) for key in rows}]
            vessel = draw.choice(free) if free and self.chance(0.5) else f"{draw.choice(VESSELS)} {self.next()}"
            item, tool = {"vessel": vessel, **self.values()}, "add_record"
            args["item"] = item
        elif turn < 0.85:
            key = draw.choice(rows)
            item, tool = self.values(), "edit_record"
            args |= {"record": self.both.id_of(key), "changes": item, "_key": key}
        else:
            key = draw.choice(rows)
            return "change_records", {"operation": "records.retract", "arguments": {"collection": LEDGER, "item_id": self.both.id_of(key), "why": WHY}, "_key": key}
        if self.chance(0.0 if self.links else 0.5):
            field = draw.choice(["draught", "keel", f"mast_{self.next()}"])
            item[field] = draw.choice(["deep", 4, "2026-02-03", True])
            args["options"] = {"new_fields": [field]}
        if self.chance(0.1):
            item["crew"] = "a few"  # Python refuses it, and keeps the row
        return tool, {**args, **when}

    def plan_call(self) -> tuple[str, dict[str, Any]]:
        draw, rows = self.draw, self.rows(SHELF_ID)
        args: dict[str, Any] = {"collection": SHELF, "why": WHY}
        more: dict[str, Any] = draw.choice([{}, {"due": "2026-04-05"}, {"priority": "high"}, {"window_start": "2026-04-01", "window_end": "2026-04-03"},
                                            {"window_start": "2026-04-01"}, {"results": [self.link()]}])
        if self.chance(0.55) or not rows:
            item = {"title": f"Aim {self.next()}", **more}
            above = [key for key in rows if self.value(key, "kind") == "outcome"]
            if above and self.chance(0.6):
                item |= {"kind": "initiative", "status": "active", **AGREED, "parent": f"evermatter://plan/{SHELF_ID}/{draw.choice(above)}"}
            elif self.chance(0.5):
                item |= {"kind": "outcome", "status": "active", **AGREED}
            return "add_plan_item", {**args, "item": item}
        key = draw.choice(rows)
        args |= {"plan_item": self.both.id_of(key), "_key": key}
        if self.chance(0.3):
            return "edit_plan_item", {**args, "status": draw.choice(["active", "waiting", "completed"])}
        return "edit_plan_item", {**args, "changes": more or {"priority": draw.choice(["high", "low", "none"])}}

    async def new_collection(self) -> None:
        """Both make a collection of one title, or of two that are alike."""
        ours, theirs = self.titles.pop(self.draw.randrange(len(self.titles)))
        if self.chance(0.5):
            ours, theirs = theirs, ours

        def call(title: str, buoy: str) -> dict[str, Any]:
            return {"collection": title, "new_collection": {"natural_key": ["buoy"]}, "item": {"buoy": buoy, "depth": 2}, "why": WHY}

        same = self.chance(0.4)

        async def meanwhile() -> None:
            await self.both.tool("add_record", **call(theirs, "north" if same else "south"))

        await self.both.ask("add_record", call(ours, "north"), meanwhile if self.chance(0.8) else None, f"makes {theirs!r}")
        await self.both.quiet()

    async def step(self) -> None:
        await self.both.quiet()
        if self.titles and self.chance(0.08):
            return await self.new_collection()
        tool, args = self.ledger_call() if self.chance(0.65) else self.plan_call()
        key = args.pop("_key", None)
        said, work = "nobody", None
        if self.chance(0.9):
            said, work = self.about({**args.get("arguments", args), "_key": key})
        before = {held for (held,) in self.both.rows("SELECT held_id FROM held_candidates")}
        await self.both.ask(tool, self.spelled(args), work, said)
        kept = [held for (held,) in self.both.rows("SELECT held_id FROM held_candidates") if held not in before]
        if len(kept) == 1 and tool in ("add_record", "edit_record") and args["collection"] == LEDGER and "options" not in args:
            self.held.append((tool, {**args, **({"_key": key} if key else {})}, kept[0]))
        if any(word in said for word in ("page", "file")):
            await self.mend()
        if any(word in said for word in ("takes the crew", "required", "keys the", "dates the", "totals", "a class", "archives", "drops the")):
            await self.restore()

    async def restore(self) -> None:
        """The manifest as the story began with, with the fields that came since."""
        def back(text: str) -> str:
            for old, new in (("crew: {type: string}", "crew: {type: integer}"), ("crew: {type: integer, required: true}", "crew: {type: integer}"),
                             ("natural_key: [vessel, crew]", "natural_key: [vessel]"), ("lifecycle: archived", "lifecycle: active")):
                text = text.replace(old, new)
            text = re.sub(r"sensitivity: \[financial\]\n|dated: \{.*\}\n", "", text)
            if self.extra != "totals":
                text = text.replace(TOTALS, "")
            if "tons:" not in text:
                text = text.replace("  fields:\n", "  fields:\n    tons: {type: number}\n", 1)
            return text

        await self.both.revise(LEDGER, back)


def told(asked: list[calls.Asked]) -> str:
    return "\n\n".join(f"{each.tool} {json.dumps(each.args, ensure_ascii=False)[:900]}\n{each.wrong[:6000]}" for each in asked if each.wrong)


def tally(asked: list[calls.Asked]) -> dict[str, dict[str, int]]:
    """What became of the calls, by command: saved by the engine, or refused under which name, and whether Python saved it."""
    found: dict[str, Counter[str]] = {}
    for each in asked:
        found.setdefault(each.tool, Counter())[f"{'python saved' if each.is_saved else 'python refused'}, {each.made.get('refused', 'ENGINE SAVED')}"] += 1
    return {name: dict(sorted(counted.items())) for name, counted in sorted(found.items())}


async def told_story(both: Between, seed: int, count: int) -> None:
    story = Story(both, seed)
    await story.build()
    while len(both.calls) < count:
        await story.step()


SEEDS = range(*map(int, os.environ.get("OVERTAKEN_SEEDS", "20:21").split(":")))


@pytest.mark.parametrize("seed", SEEDS)
def test_a_save_that_another_writer_overtook_is_what_python_saves(between, binary, seed):  # noqa: F811
    """Any call of the five commands with any act of another writer between its plan and its commit: the same rows in every
    table and the same answer as Python's, or a refusal."""
    calls.run(between, lambda both: told_story(both, seed, int(os.environ.get("OVERTAKEN_CALLS", "9"))))
    asked = between.judged(binary)
    # Only a collection that the other writer makes is new beside the store. The store writes the manifests that it holds
    # again after each save, and a check that took one of those for a change would leave every later save to Python.
    given_up = {name: between.said[name] for name, why in between.moved.items() if why == "change_beside_the_store"}
    assert all(said.startswith("makes ") for said in given_up.values()), given_up
    saved = [each for each in asked if each.is_saved and "refused" not in each.made]
    assert len(saved) >= 3, tally(asked)
    assert not told(asked), told(asked)


# --- what no commit moves with -----------------------------------------------------------------------------

def _filed(title: str, *, plan: bool = False) -> str:
    """The manifest of a collection that is kept in files."""
    fields = calls.CORE if plan else {"buoy": "{type: string, required: true}", "depth": "{type: integer}"}
    return calls.manifest(9, title, fields, key="title" if plan else "buoy", plan=plan).replace("strategy: sqlite", "strategy: markdown-items")


async def plain(both: Between) -> Story:
    """A story whose ledger has no link, no total and no class, so that the engine takes every call on it."""
    story = Story(both, 1)
    story.chance = lambda _part: False  # type: ignore[method-assign]
    story.draw = random.Random(next(seed for seed in range(99) if random.Random(seed).choice(list(EXTRAS)) == "nothing"))
    await story.build()
    await both.quiet()
    return story


def start(title: str) -> dict[str, Any]:
    return {"collection": title, "new_collection": {"natural_key": ["buoy"]}, "item": {"buoy": "north", "depth": 2}, "why": WHY}


def unasked(both: Between, binary: str) -> str:  # noqa: F811
    """What the engine saved of calls that Python does not save in the store."""
    asked = both.judged(binary)
    assert asked and not any(each.is_saved for each in asked), "Python makes this save in the store too"
    return told(asked)


def test_no_second_collection_is_made_of_a_title_that_a_collection_of_files_just_took(between, binary):  # noqa: F811
    """A person would find two collections of one title, one of which nobody asked for. From then on each save and each
    question by that title is refused as ambiguous, so the row that was just saved is out of reach by its own title.

    Another program, such as a sync of the folder, brings a collection that is kept in files while the engine plans.
    Python takes the row to that collection. The engine goes by the titles that it was told before (`create.rs`,
    `is_taken`), and the file moves nothing in the store, so only the worker can tell."""
    async def story(both: Between) -> None:
        await plain(both)

        async def comes() -> None:
            (both.root / both.records / "Odd shelf/Items").mkdir(parents=True)
            await both.page("Records/Odd shelf/_collection", _filed("Net store"), file_only=True)

        await both.ask("add_record", start("Net store"), comes, "a collection of files comes")

    calls.run(between, story)
    assert not (wrong := unasked(between, binary)), wrong


def test_no_row_goes_to_a_title_that_two_collections_have_by_now(between, binary):  # noqa: F811
    """A person would see a row, an edit or a retraction land in one of two collections of the same title, and no word
    that there are two. Python refuses each of the five commands with AMBIGUOUS_COLLECTION, and says to name one by its path.

    It is the same stale list as in the test above, read by `records.rs` where a title is looked up."""
    async def story(both: Between) -> None:
        made = await plain(both)
        row, item = (both.id_of(made.rows(each)[0]) for each in (LEDGER_ID, SHELF_ID))
        ledger, shelf = ({"collection": title, "why": WHY} for title in (LEDGER, SHELF))
        for tool, args in (
            ("add_record", {**ledger, "item": {"vessel": "Tern barge"}}),
            ("edit_record", {**ledger, "record": row, "changes": {"crew": 3}}),
            ("change_records", {"operation": "records.retract", "arguments": {**ledger, "item_id": row}}),
            ("add_plan_item", {**shelf, "item": {"title": "Paint the rail"}}),
            ("edit_plan_item", {**shelf, "plan_item": item, "changes": {"priority": "low"}}),
        ):
            is_plan = "plan" in tool
            page = f"{'Planning' if is_plan else 'Records'}/Odd shelf/_collection"
            await both.ask(tool, args, lambda page=page, is_plan=is_plan: both.page(
                page, _filed(SHELF if is_plan else LEDGER, plan=is_plan), file_only=True), "a collection of files comes")
            (both.root / f"{both.below}{page}.md").unlink()
            await both.quiet()

    calls.run(between, story)
    assert not (wrong := unasked(between, binary)), wrong


def test_a_row_goes_to_the_collection_at_its_path_whoever_takes_the_title(between, binary):  # noqa: F811
    """A person who says which collection they mean would hear that there are two, or wait for a save that is made again
    for a file that has no part in it. The engine is told here that nobody looked for such files."""
    async def story(both: Between) -> None:
        await plain(both)
        for folder, title, tool, item in (
            ("Records", LEDGER, "add_record", {"vessel": "Tern barge"}), ("Planning", SHELF, "add_plan_item", {"title": "Paint the rail"}),
        ):
            page = f"{folder}/Odd shelf/_collection"
            args = {"collection": by_path(f"{both.below}{folder}", title), "item": item, "why": WHY}
            await both.ask(tool, args, lambda page=page, title=title, folder=folder: both.page(
                page, _filed(title, plan=folder == "Planning"), file_only=True), "a collection of files comes")
            (both.root / f"{both.below}{page}.md").unlink()
            await both.quiet()

    calls.run(between, story)
    asked = between.judged(binary)
    assert not between.moved, "the worker gave up a save that rests on no such file"
    assert len(asked) == 2 and all(each.is_saved and "refused" not in each.made for each in asked), tally(asked)
    assert not told(asked), told(asked)


def test_nothing_is_started_unasked_once_the_owner_has_said_no(between, binary):  # noqa: F811
    """A person who has just turned the involvement of Evermatter off would still find a new collection, or a new field in
    a collection of theirs, that nobody confirmed. Python refuses both (AUTOMATIC_CREATION_REFUSED,
    AUTOMATIC_FIELDS_REFUSED).

    The setting is stated with the call (`create.is_silent`, `fields.automatic`). It lies in no page and not in the
    policy, so neither the trail nor the digest of the policy tells that it changed. It is the setting of the machine:
    one that a user saves for themselves is kept for the whole request, so it changes under no call."""
    async def involve(how: str) -> None:
        await asyncio.to_thread(prominence.write_prominence, how)

    async def story(both: Between) -> None:
        await plain(both)
        for args in (start("Net store"), {
            "collection": LEDGER, "item": {"vessel": "Tern barge", "mast": 2}, "options": {"new_fields": ["mast"]}, "why": WHY,
        }):
            await involve("balanced")
            await both.quiet()
            await both.ask("add_record", args, lambda: involve("off"), "the owner turns it off")

    calls.run(between, story)
    assert not (wrong := unasked(between, binary)), wrong
