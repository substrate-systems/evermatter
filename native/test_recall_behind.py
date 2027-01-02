"""A recall after a save, before the index and the catalogue have followed it.

The spec defines such a reply by the store and the two files alone: what Python answers when it holds no map of an
earlier build. The engine gives that reply, or leaves the recall to Python by the name of what is behind. The tests hold
the background jobs still, so that both sides answer from the same rows.
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import random
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest
import test_recall_hunt as hunting
import test_recall_parity as harness
from _public_call import public_call
from test_managed_collections_migration import loopback_coordinator
from test_read_page_parity import call, store_vault
from test_recall_parity import (
    LEDGER,
    LOOSE,
    NOTES,
    at_one_time,
    behind,
    built_engine,  # noqa: F401
    compact,
    coordinator_url,  # noqa: F401
    difference,
    engine,  # noqa: F401
    engine_fetch,
    engine_recall,
    hook_fetch,
    indexed,
    ledger,
    names_read,
    packets,  # noqa: F401
    published,
    register,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    seed,
    store_key,
    unread,
    vault_root,  # noqa: F401
    warmed,
)
from test_search_parity import serving, settled

from evermatter import (
    commands,
    context_catalogue,
    context_views,
    due_state,
    episode_nudge,
    init,
    kbdir,
    read_door_recall,
    read_engine_client,
    read_engine_recall_state,
    read_engine_recall_steady,
    readiness,
    reply_judge,
    reserved_paths,
    working_set_index,
    working_set_runtime,
    writer_lease,
)
from evermatter.collection_store import capability, connection
from evermatter.governance import policy
from evermatter.governance.principal import library_scope, owner_principal, request_scope
from evermatter.vault_store import importer, projector

pytestmark = pytest.mark.timeout(550)

ONE = pytest.mark.parametrize("engine", [1 << 30], indirect=True)
PRODUCTS = "Knowledge Base/Products"
#: A turn that no page of these tests answers to but one of `LOOSE`.
APART = {"turn": "Tell me about the Quillon Vantry window."}


#: What a service takes as an insight: one with an observation.
HERON = "The heron ladder stands by the lock.\n\n## Observations\n- [finding] It has nine rungs #timber"


def _page(title: str, body: str, kind: str = "insight", **fields: str) -> str:
    extra = "".join(f"{name}: {value}\n" for name, value in fields.items())
    return f"---\ntype: {kind}\nstatus: active\nupdated: 2026-09-10\n{extra}---\n\n# {title}\n\n## Summary\n\n{body}\n"


PAGES = LOOSE | {
    # An edit can say that a page stands alone only when the page has an identity.
    f"{NOTES}/gull-count.md": _page(
        "Gull count", "Forty gulls sit on the breakwater.\n\n## Observations\n\n- [finding] They came at dawn #birds",
        exomem_id="7b1d2f3a-5c6e-4d8f-9a0b-1c2d3e4f5a6c"),
    f"{NOTES}/eel-trap.md": _page("Eel trap", "The trap lies under the jetty."),
    f"{NOTES}/peat-stack.md": _page("Peat stack", "The peat dries behind the barn."),
    f"{PRODUCTS}/Tar kettle.md": _page(
        "Tar kettle", f"It holds ten litres of tar. It hangs over [[{NOTES}/eel-trap|the trap]].", "note"),
}


def catalogued(root: Path, stamp: str) -> None:
    context_catalogue._fold_all(root, stamp, "not_built")


def recorded_key(root: Path) -> str:
    """The state of the store that the index was built from."""
    with closing(sqlite3.connect(working_set_index.sidecar_path(root))) as sidecar:
        return sidecar.execute("SELECT value FROM index_meta WHERE key = 'freshness_key'").fetchone()[0]


def ready(root: Path) -> None:
    """What a recall never waits for. A managed process also has the names of the private pages before it serves."""
    warmed(root)
    if not reserved_paths.identity_catalogue_ready(root):
        reserved_paths.schedule_identity_catalogue_warm(root)
        assert reserved_paths.await_identity_catalogue_warm(root, 60)


def owed(root: Path) -> list[str]:
    """The pages that the store has yet to read after a save."""
    with closing(sqlite3.connect(f"file:{connection.store_path(root)}?mode=ro", uri=True)) as store:
        rows = store.execute("SELECT path FROM store_derivation_queue JOIN store_pages USING (path)")
        return [path for path, in rows]


class Held:
    """A running service whose background jobs stand still, and the engine beside it.

    The suite's process is not a managed one, so a recall would bring the index and the catalogue up itself. While both
    sides are asked, it is one: the service that people use answers from the rows that stand, and leaves them to the jobs.
    """

    def __init__(self, root: Path, engine_client, packets: list[dict], monkeypatch) -> None:  # noqa: F811
        self.root, self.engine, self.packets = root, engine_client, packets
        self.serves = False
        for module in (working_set_runtime, context_catalogue):
            monkeypatch.setattr(module, "_managed", lambda: self.serves)
        monkeypatch.setattr(working_set_runtime, "_schedule_build", lambda *_args, **_named: None)
        monkeypatch.setattr(context_catalogue, "keep_current", lambda _root: True)
        self.engine.reopen_store(1)

    async def both(self, args: dict, *, hook: bool = False):
        """Python's packet from the rows that stand now, None where it refuses the call, and the engine's reply."""
        self.serves = True
        try:
            return await self._both(args, hook)
        finally:
            self.serves = False

    async def _both(self, args: dict, hook: bool):
        served = None
        for _ in range(40):
            await asyncio.to_thread(ready, self.root)
            episode_nudge.reset_state()
            with context_views._OWNER_MAPS_LOCK:
                context_views._OWNER_MAPS.clear()
            self.packets.clear()
            if hook:
                await hook_fetch(self.client, args)
            else:
                reply = await self.client.call_tool(*public_call("recall_context", args), raise_on_error=False)
                if reply.is_error or not self.packets:
                    return None, None
            kept = self.packets[-1]
            if "request_budget" in kept["packet"]:
                await asyncio.sleep(0.2)
                continue
            ask = functools.partial(engine_fetch, kept) if hook else engine_recall
            served = await asyncio.to_thread(ask, self.engine, self.root, args)
            if served.reason == "due_state_behind":
                # These tests write pages beside the service's saves, which bring what is due with them.
                await asyncio.to_thread(due_state.reconcile, self.root)
            elif served.reason in ("warming", "due_rows_late", "citations"):
                await asyncio.sleep(0.1)
            elif served.status == "served" and unread(kept["packet"]) - unread(served.reply):
                await asyncio.sleep(0.2)
            else:
                break
        assert served, kept["packet"]["request_budget"]
        return kept["packet"], served

    async def same(self, args: dict, **how) -> dict:
        """The reply that both sides give."""
        packet, served = await self.both(args, **how)
        assert served and served.status == "served", (args, served)
        found = difference(packet, at_one_time(packet, served.reply))
        assert not found, f"{args}\n{found[:4000]}"
        return packet

    async def older(self, args: dict, key: str, **how) -> dict:
        """The reply that both sides give from rows of the state `key`, which it names."""
        packet = await self.same(args, **how)
        state = packet["generation"]
        assert (packet["map"]["stale"], state.get("index_stale"), state["freshness_key"]) == (True, True, key), state
        return packet

    async def left(self, args: dict, why: str) -> None:
        """The engine leaves this recall to Python, because of what is behind."""
        packet, served = await self.both(args)
        assert packet is not None and served.reply is None and behind(served), (why, args, served)

    async def read(self) -> None:
        """Wait until the store has read what was saved. The index and the catalogue still stand as they did."""
        await settled(self.root, await asyncio.to_thread(owed, self.root), files=False)

    async def save(self, tool: str, args: dict) -> None:
        await call(self.client, tool, args)
        await self.read()

    async def write(self, pages: dict[str, str]) -> None:
        await asyncio.to_thread(seed, self.root, pages)
        await self.read()

    def run(self, scenario) -> None:
        async def whole() -> None:
            async with serving() as self.client:
                await scenario()

        readiness.reset()
        try:
            asyncio.run(whole())
        finally:
            readiness.reset()


@pytest.fixture
def held(vault_root, engine, tmp_path, packets, monkeypatch) -> Held:  # noqa: F811
    monkeypatch.setenv("EVERMATTER_REST_API_KEY", "an-invented-key")
    monkeypatch.setenv("EVERMATTER_CONFIG_PATH", str(tmp_path / "machine.json"))
    monkeypatch.delenv("EVERMATTER_PROMINENCE", raising=False)
    return Held(vault_root, read_engine_client.ReadEngineClient(engine[1]), packets, monkeypatch)


@ONE
def test_the_recall_after_each_kind_of_save_is_pythons(held, monkeypatch):
    """Catches a reply that names a page as it was, one that hides that it is behind, and an engine that leaves every
    recall to Python until the jobs have run."""
    root = held.root
    gulls = f"{NOTES}/gull-count.md"

    async def scenario() -> None:
        await held.write(PAGES)
        await asyncio.to_thread(indexed, root)
        assert "index_stale" not in (await held.same(APART))["generation"], "control: nothing is behind"
        key = await asyncio.to_thread(recorded_key, root)

        async def apart(*unsaid: str) -> dict:
            """A recall that the changed pages cannot touch. It names none of them."""
            assert await asyncio.to_thread(store_key, root) != key, "control: the save moved the store's state"
            packet = await held.older(APART, key)
            assert not [name for name in unsaid if name in compact(packet)], packet
            return packet

        await held.save("create_note", {
            "title": "Heron ladder", "type": "insight", "unlinked_reason": "standalone",
            "content": HERON})
        packet = await apart("Heron ladder")
        await held.left({"turn": "Where does the heron stand?"}, "one word of a new page's title")
        await held.left(hunting.after("Draft it", "What is the Heron ladder?"), "an earlier message names it")
        await held.left({"turn": "Is it late?", "conversation": {"focus": "the Heron ladder"}}, "the focus names it")
        await held.older({**APART, "continuity": packet["continuity"]}, key)
        await held.older({"turn": "Thanks!"}, key)
        session = {"turn": "", "client": "claude-code", "session": "ep-" + "5a" * 16}
        await held.older(session, key, hook=True)

        # A second save before the jobs have followed the first.
        await held.save("edit_note", {
            "note": gulls, "action": "replace_text", "old_text": "Forty gulls", "new_text": "Fifty gulls",
            "why": "They were counted again", "unlinked_reason": "standalone"})
        await apart("Heron ladder", "gulls")
        await held.left({"turn": "What does the gull count say?"}, "an edited note")

        refreshed = {"turn": "What does the Tar kettle hold?", "trigger": "task_refresh",
                     "conversation": {"focus": "What are the Cargo Sled constraints?"}}
        await held.older(refreshed, key)
        await held.save("manage_memory_file", {
            "operation": "delete", "path": f"{NOTES}/eel-trap.md", "confirm": True, "force_orphan": True})
        await apart("Eel trap", "eel-trap")
        await held.left(refreshed, "the turn reaches an anchor with a link to a page that is gone")
        await held.save("manage_memory_file", {
            "operation": "move", "old_path": f"{NOTES}/peat-stack.md", "new_path": f"{NOTES}/turf-stack.md"})
        await apart("peat-stack", "turf-stack")
        await held.left({"turn": "Where is the peat stack?"}, "a moved note")
        await held.write({f"{NOTES}/quillon-window.md": PAGES[f"{NOTES}/quillon-window.md"].replace(
            "status: active", "status: superseded")})
        await held.left(APART, "the page that the turn is about is superseded")
        await held.older({"turn": "What are the Cargo Sled constraints?"}, key)

        # The index follows first, and the catalogue after it.
        stamp = await asyncio.to_thread(store_key, root)
        await asyncio.to_thread(working_set_index.WorkingSetIndex(root).rebuild, freshness_stamp=stamp)
        assert await asyncio.to_thread(recorded_key, root) == stamp
        await held.older({"turn": "What are the Cargo Sled constraints?"}, key)
        await asyncio.to_thread(catalogued, root, stamp)
        packet = await held.same({"turn": "Tell me about the Heron ladder."})
        assert packet["map"]["stale"] is False and "index_stale" not in packet["generation"], packet["generation"]
        assert "Heron ladder" in compact(packet) and "eel-trap" not in compact(packet), packet

        # A fold can stamp the catalogue with the store's newest state over an index that has not followed it.
        await held.save("edit_note", {
            "note": gulls, "action": "replace_text", "old_text": "Fifty gulls", "new_text": "Sixty gulls",
            "why": "They were counted again", "unlinked_reason": "standalone"})
        await asyncio.to_thread(catalogued, root, await asyncio.to_thread(store_key, root))
        await held.older({"turn": "What are the Cargo Sled constraints?"}, stamp)

        monkeypatch.setattr(read_engine_recall_state, "SERVES_BEHIND", False)
        read_engine_recall_steady._values_of.cache_clear()
        await held.left({"turn": "What are the Cargo Sled constraints?"}, "the switch is off")

    held.run(scenario)


@ONE
def test_a_page_counts_for_a_request_before_its_file_is_written(held, monkeypatch):
    """Catches a recall that takes a saved page for one that is gone, because its file follows the save."""
    asked = {"turn": "What does the Tar kettle hold?", "trigger": "task_refresh",
             "conversation": {"focus": "What are the Cargo Sled constraints?"}}

    async def scenario() -> None:
        # Only the files wait. The store has read each page, and the index and the catalogue have it.
        monkeypatch.setattr(projector.Projector, "run_pass", lambda _self: projector.PassReport())
        await held.write(PAGES)
        await asyncio.to_thread(indexed, held.root)
        packet = await held.same(asked)
        assert not (held.root / f"{PRODUCTS}/Tar kettle.md").exists(), "control: its file is not written"
        assert packet["intent_resolution"] == {"status": "resolved"}, packet["intent_resolution"]

    held.run(scenario)


@ONE
def test_a_changed_page_that_every_recall_reads_is_left_to_python(held):
    """Catches a map that lists an anchor as it was, and a recall that misses a new stance, a new skill or a new project
    without a word. The turn names none of them."""
    root, kettle = held.root, f"{PRODUCTS}/Tar kettle.md"
    changes = {
        "an anchor on the map": {kettle: PAGES[kettle].replace("# Tar kettle", "# Pitch kettle")},
        "a new project": {"Knowledge Base/_Schema/project-keys.yaml":
                          "projects:\n  northern-corridor:\n    folder: Northern Corridor\n    category: logistics\n"
                          "  kelp-farm:\n    folder: Kelp Farm\n    category: sea\n"},
        "a skill": {"Knowledge Base/Skills/net-mending/SKILL.md":
                    "---\nname: net-mending\ndescription: Use when a net is torn.\ntype: procedure\nstatus: active\n---\n\n"
                    "# Net mending\n\nTie it.\n"},
        "a stance": {"Knowledge Base/Notes/Insights/plain-speech.md":
                     _page("Plain speech", "Short words are best.", stance="true")},
    }

    async def scenario() -> None:
        await held.write(PAGES)
        for what, pages in changes.items():
            await asyncio.to_thread(indexed, root)
            packet = await held.same(APART)
            assert packet["map"]["stale"] is False, what
            assert what != "an anchor on the map" or "Tar kettle" in compact(packet["map"]), packet["map"]
            await held.write(pages)
            await held.left(APART, what)

    held.run(scenario)


@ONE
def test_a_new_record_row_leaves_nothing_behind(held, register):  # noqa: F811
    """Catches a recall that is called behind for a row of a collection, which no index holds, and a row that hides that
    a page is behind."""
    root, path, turn = held.root, f"{LEDGER}/_collection.md", {"turn": "What does the Beacon ledger say?"}
    register(path, ledger("Beacon ledger", "", "a1"), [{"night": "2026-09-01", "keeper": "Marit"}])

    async def noted(night: str) -> None:
        await held.save("add_record", {"collection": path, "why": "An invented night", "item": {"night": night}})
        await asyncio.to_thread(published, root)
        await asyncio.to_thread(names_read, root)

    async def scenario() -> None:
        await asyncio.to_thread(harness.seed, root, PAGES)
        await held.read()
        await asyncio.to_thread(indexed, root)
        key = await asyncio.to_thread(recorded_key, root)
        await noted("2026-09-02")
        assert await asyncio.to_thread(store_key, root) == key, "control: a row changes no page"
        packet = await held.same(turn)
        assert packet["map"]["stale"] is False and "index_stale" not in packet["generation"], packet["generation"]
        await held.save("create_note", {
            "title": "Heron ladder", "type": "insight", "unlinked_reason": "standalone",
            "content": HERON})
        await noted("2026-09-03")
        await held.older(turn, key)

    held.run(scenario)


@ONE
def test_a_plan_item_opened_again_before_the_catalogue_follows_is_left_to_python(held, monkeypatch):
    """An item was finished and is open again, and only the index has followed. Catches a map without the open item: Python
    compares each item with the store, and puts this one back on the map."""
    from test_agenda import dated_plan
    from test_collection_store_writer import manifest_path

    # Most of the packet is the map's, so that it has room for the item. The engine is told this share too.
    monkeypatch.setattr(context_views, "TURN_SLICE_SHARE", 0.15)
    root, path, turn, title = held.root, manifest_path("planning"), {**APART, "max_chars": 8_000}, "Sweep the bench"
    [command] = (one for one in commands.PRODUCT_COMMANDS if one.name == "plan_memory")

    def ask(action: str, **args) -> dict:
        with request_scope(owner_principal(surface="mcp")), library_scope():
            reply = writer_lease.invoke_command(command, root, action=action, collection=path, **args)
        assert not reply.get("error"), reply
        published(root)
        return reply

    def becomes(status: str) -> None:
        [row] = ask("query")["rows"]
        ask("update", item_id=row["id"], why="It changed.", changes={"status": status})

    def planned() -> None:
        with request_scope(owner_principal(surface="mcp")), library_scope():
            made = writer_lease.invoke_command(
                command, root, action="create", manifest_path=path, why="An invented plan",
                manifest_text=dated_plan().replace("strategy: markdown-items", "strategy: sqlite"))
        assert not made.get("error"), made
        ask("add", why="An invented plan", item={
            "title": title, "kind": "outcome", "status": "planned", "commitment": "committed", "horizon": "week"})
        # The watcher of a running service gives a manifest its rows after the store wrote its file.
        importer.Importer(root).import_paths([path])
        becomes("completed")

    async def scenario() -> None:
        await held.write(PAGES)
        await asyncio.to_thread(planned)
        await held.read()
        await asyncio.to_thread(indexed, root)
        assert title not in compact((await held.same(turn))["map"]), "control: a finished item is off the map"

        await asyncio.to_thread(becomes, "planned")
        stamp = await asyncio.to_thread(store_key, root)
        await asyncio.to_thread(working_set_index.WorkingSetIndex(root).rebuild, freshness_stamp=stamp)
        packet, _served = await held.both(turn)
        assert title in compact(packet["map"]) and packet["map"]["stale"], "control: Python puts it back"
        await held.left(turn, "an item that is open again")

        await asyncio.to_thread(catalogued, root, stamp)
        assert title in compact((await held.same(turn))["map"])

    held.run(scenario)


@ONE
def test_a_map_that_the_caller_holds_is_not_called_unchanged_over_a_changed_page(held):  # noqa: F811
    """The caller holds the map, so the reply has none of its lines. Catches an engine that then asks about none of the
    pages and says "unchanged", where Python sees that a page on it has another title."""
    # The caller holds the map only when the reply had room for all of it.
    root, kettle, roomy = held.root, f"{PRODUCTS}/Tar kettle.md", {**APART, "max_chars": 8_000}

    async def scenario() -> None:
        await held.write(PAGES)
        await asyncio.to_thread(indexed, root)
        holding = {**roomy, "continuity": (await held.same(roomy))["continuity"]}
        assert (await held.same(holding))["map"].get("unchanged"), "control: the caller holds this map"
        key = await asyncio.to_thread(recorded_key, root)
        await held.write({f"{NOTES}/plover-nest.md": _page("Plover nest", "It lies in the shingle.")})
        assert (await held.older(holding, key))["map"].get("unchanged"), "control: a page that no line is of"
        await held.write({kettle: PAGES[kettle].replace("# Tar kettle", "# Pitch cauldron")})
        packet, _served = await held.both(holding)
        assert not packet["map"].get("unchanged") and "Pitch cauldron" in compact(packet["map"]), "control: Python"
        await held.left(holding, "a page on the map that the caller holds has changed")

    held.run(scenario)


@ONE
def test_python_shows_a_project_and_a_topic_as_they_are_now(held):  # noqa: F811
    """The engine leaves these recalls to Python. Catches a Python that then gives the project that was taken off the
    list, the name that another had, or the date of the topic's deleted page."""
    root, note, day = held.root, f"{NOTES}/reed-bed.md", "2026-11-11"
    registry = "Knowledge Base/_Schema/project-keys.yaml"
    project = "  {}:\n    folder: {}\n    category: works\n"
    # The map cuts its last entries, and a project without a date is one of them. So the reply has room for all of them.
    roomy = {**APART, "max_chars": 8_000}

    async def scenario() -> None:
        await held.write(PAGES | {
            registry: f"projects:\n{project.format('slate-quay', 'Slate Quay')}{project.format('kelp-farm', 'Kelp Farm')}",
            "Knowledge Base/_Schema/source-taxonomy.yaml":
                "schema_version: 1\ndomains:\n  games: {label: Reed games}\n",
            note: _page("Reed bed", "Reeds stand in it.", topics="[games]").replace("2026-09-10", day)})
        await asyncio.to_thread(indexed, root)
        shown = compact((await held.same(roomy))["map"])
        missed = [said for said in ("Slate Quay", "Kelp Farm", "Reed games", day) if said not in shown]
        assert not missed, f"control: the map has them, not {missed}: {shown}"
        await held.write({registry: f"projects:\n{project.format('slate-quay', 'Granite Quay')}"})
        await held.save("manage_memory_file", {
            "operation": "delete", "path": note, "confirm": True, "force_orphan": True})
        for phase in ("before the first job", "between the two jobs", "after both"):
            packet, served = await held.both(roomy)
            shown = compact(packet["map"])
            assert "Granite Quay" in shown, phase
            assert not [said for said in ("Slate Quay", "Kelp Farm", "Reed games", day) if said in shown], phase
            assert (served.reply is None) == (phase != "after both"), (phase, served)
            if phase == "before the first job":
                stamp = await asyncio.to_thread(store_key, root)
                await asyncio.to_thread(working_set_index.WorkingSetIndex(root).rebuild, freshness_stamp=stamp)
            else:
                await asyncio.to_thread(catalogued, root, stamp)

    held.run(scenario)


def _close_to_everyone(root: Path, pages: list[str]) -> None:
    """A rule of the owner's by which nobody is shown these pages."""
    for folder, name, text in (
        ("scopes", "closed", "id: 01ARZ3NDEKTSV4RRFFQ69G5FAW\nname: Closed\npaths: "
         + json.dumps([page.removeprefix("Knowledge Base/") for page in pages])),
        ("rules", "closed-owner", 'id: 01ARZ3NDEKTSV4RRFFQ69G5FB1\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAW"]\n'
         "audience: owner\nceiling: 0"),
    ):
        file = policy.governance_root(root) / folder / f"{name}.yaml"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(f"governance_version: 1\n{text}\n", encoding="utf-8")


@ONE
def test_a_page_closed_after_the_last_fold_leaves_in_no_reply_of_the_engine(held):
    """Catches a map line, a lead or a count from older rows that still tells of a page which the owner closed after the
    index and the catalogue were built. Neither of them knows that rule.

    A reply of just before the rule carries a record of each page that it names, so the door keeps the whole of it back
    for any one of them. A count names no page. For that the governance has moved between the read and the release. And
    the engine answers nothing more while there is a rule."""
    root = held.root
    closed = {"Quillon Vantry window": f"{NOTES}/quillon-window.md", "Tar kettle": f"{PRODUCTS}/Tar kettle.md"}
    turns = (APART, {"turn": "What are the Cargo Sled constraints?"}, {"turn": "Thanks!"})

    def kept_back(served, args: dict) -> list[str]:
        with request_scope(owner_principal(surface="mcp")), library_scope():
            return sorted(read_door_recall.withheld(root, served, args))

    async def scenario() -> None:
        await held.write(PAGES)
        await asyncio.to_thread(indexed, root)
        await held.save("create_note", {
            "title": "Heron ladder", "type": "insight", "unlinked_reason": "standalone",
            "content": HERON})
        before = await asyncio.to_thread(read_engine_client.governance_digest, root)
        earlier = []
        for args in turns:
            _packet, served = await held.both(args)
            assert served.status == "served" and served.reply["generation"].get("index_stale") is True, (args, served)
            lets_go, recorded = read_door_recall.let_go(served), {record["path"] for record in served.records}
            unplaced = [name for name in reply_judge.only_named(served.reply, {}) if not lets_go(name)]
            unplaced += [title for title, path in closed.items() if title in compact(served.reply) and path not in recorded]
            assert not unplaced, f"no record tells the door of {unplaced}"
            assert await asyncio.to_thread(kept_back, served, args) == [], "control: nothing is closed yet"
            earlier.append((args, served, sorted(recorded.intersection(closed.values()))))
        assert earlier[0][2] == sorted(closed.values()), "control: the first reply names both pages"

        await asyncio.to_thread(_close_to_everyone, root, list(closed.values()))
        assert await asyncio.to_thread(read_engine_client.governance_digest, root) != before
        for args, served, named in earlier:
            assert await asyncio.to_thread(kept_back, served, args) == named, args
            now = await asyncio.to_thread(engine_recall, held.engine, root, args)
            assert (now.status, now.reason, now.reply) == ("not_served", "governance", None), args

    held.run(scenario)


# ------------------------------------------------------------------------------------------------------ random saves


async def saved(held: Held, vault, tally: Counter) -> None:  # noqa: F811
    """One to three saves of a kind that people make."""
    rng = vault.rng
    for _ in range(rng.randint(1, 3)):
        kind = rng.choice(("new", "new", "text", "text", "status", "place"))
        tally[f"save: {kind}"] += 1
        if kind == "new":
            made = vault.add(rng.randint(1, 2))
        elif kind == "place":
            await hunting.change(held.client, vault, hunting.Tally())
            continue
        else:
            path = rng.choice(list(vault.pages))
            text = vault.pages[path]
            text = f"{text.rstrip()}\n\n{vault.unit()}\n" if kind == "text" else text.replace(
                "status: active", "status: superseded", 1)
            vault.pages[path] = text
            made = {path: text}
        await asyncio.to_thread(seed, held.root, made)
    await held.read()


@pytest.fixture
def empty_url(tmp_path):
    """The coordinator of a vault that this test makes itself, without the pages of the other fixtures."""
    with loopback_coordinator(tmp_path) as url:
        yield url


@ONE
@pytest.mark.parametrize("nested", [True, False], ids=["nested", "root"])
def test_random_saves_before_the_indexes_follow(engine, tmp_path, monkeypatch, packets, empty_url, nested):  # noqa: F811
    """Whole replies of random vaults, asked between a save and the jobs that follow it. A reply that differs from
    Python's is a fault whatever it says of itself."""
    start = int(os.environ.get("EVERMATTER_HUNT_SEED", 1))
    seconds = float(os.environ.get("EVERMATTER_HUNT_SECONDS", 20))
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED if nested else kbdir.Layout.ROOT)
    tally, found = Counter(), []
    with store_vault(tmp_path, monkeypatch, empty_url) as root:
        # The page read's vault releases only what its migration needs, so this comes after it.
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        held = Held(root, read_engine_client.ReadEngineClient(engine[1]), packets, monkeypatch)
        vault = hunting.Vault(random.Random(start), nested)

        async def asked(turns: int) -> None:
            last = None
            for _ in range(turns):
                args = vault.request(last)
                packet, served = await held.both(args)
                if packet is None:
                    tally["python refused the call"] += 1
                    continue
                last = packet
                if served.status != "served":
                    tally[f"left: {served.reason}"] += 1
                    continue
                tally["older" if packet["generation"].get("index_stale") else "current"] += 1
                differs = difference(packet, at_one_time(packet, served.reply))
                for _ in range(2):
                    # Python leaves out what a busy process has not built yet. Only a difference that stays counts.
                    if not differs:
                        break
                    packet, served = await held.both(args)
                    differs = served.status == "served" and difference(packet, at_one_time(packet, served.reply))
                if differs:
                    found.append({"args": args, "difference": differs[:2000]})

        async def scenario() -> None:
            await call(held.client, "create_note", hunting.FIRST_NOTE)
            await held.write({**vault.schema(), **vault.add(12)})
            await asyncio.to_thread(hunting.collected, root, vault, hunting.Tally())
            until = time.monotonic() + seconds
            for _ in range(200):
                if time.monotonic() > until and tally["older"]:
                    break
                await asyncio.to_thread(due_state.reconcile, root)
                await asyncio.to_thread(indexed, root)
                await asked(2)
                for _ in range(vault.rng.randint(1, 3)):
                    await saved(held, vault, tally)
                    await asked(6)

        held.run(scenario)
    print(json.dumps({"seed": start, "nested": nested, **tally}))
    assert not found, f"{len(found)} replies differ\n" + "\n".join(f"{one['args']}\n{one['difference']}" for one in found[:3])
    assert tally["older"], tally
