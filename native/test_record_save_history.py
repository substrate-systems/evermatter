"""Python and the engine save rows and plan items by turns, and Python verifies the whole history after each save.

The calls are drawn at random from a fixed seed: past, future and equal times, repairs of refused rows, refused rows that
are thrown away, rows that are taken back and come back, corrections of earlier saves, several fields at once, text with characters that newer Unicode tables order otherwise, and a clock that jumps both ways. A call that
the engine gives back goes to Python, as it does in service.

Run it with ``PYTHONPATH=src:tests:benchmarks pytest -p conftest native/test_record_save_history.py``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import json
import random
import sqlite3
import uuid
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from types import SimpleNamespace
from typing import Any

import pytest
from fastmcp import Client
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_query_records_parity import WORKS, call, collection
from test_read_engine import built_engine, engine, release, runtime_dir  # noqa: F401
from test_read_page_parity import vault_root  # noqa: F401
from test_record_saves import HARBOR_WHY, VESSELS, pages, plans, store  # noqa: F401
from test_record_saves import asked as engine_asked
from test_record_saves import tool as public_tool
from test_save_protocol import client, grant  # noqa: F401

from evermatter import page_ids, records, save_protocol, structured_collections
from evermatter import server as server_module
from evermatter.collection_store import chain, history, record_inputs, typed_storage, writer
from evermatter.vault_store import write

pytestmark = pytest.mark.timeout(900)

SAVES = 100
DAY_NS = 86_400 * 10**9
#: Composed and decomposed letters, a compatibility letter, and two marks that Unicode 16 and 17 added: a table that
#: knows such a mark orders the ones after it otherwise. The engine gives a text with the last one back.
TEXTS = [*["Étude", "E\u0301tude", "\ufb01n", "\u1100\u1161\u11a8", "x\u0307\u0323", "a\u0897\u0323", "Heron"] * 3, "a\u1acf\u0323"]
#: Texts of which YAML makes something else without quotes, or nothing at all.
LOOK_ALIKES = ["2023-02-29T03:04:05", "2026-01-02T23:59:60", "!!int ", "!!bool x", "0b_", "7", "true", "low\ttide"]
#: The register of vessels with a list of numbers.
REGISTER = VESSELS.replace("    note: {type: string}\n", "    note: {type: string}\n    draughts: {type: array, items: {type: number}}\n")
#: The same as a vault from before the store has it: Python still asks whether the header of a file gives each value back.
FILED = REGISTER.replace("strategy: sqlite", "strategy: markdown-items").replace("item_schema:\n", "view_mode: summary\nitem_schema:\n")
VESSEL: dict[str, Callable[[random.Random], Any]] = {
    "built": lambda draw: f"{draw.randrange(1990, 2031)}-05-{draw.randrange(10, 29)}",
    "moored": lambda draw: f"2026-01-{draw.randrange(10, 29)}T03:04:05{draw.choice(['Z', '.120+02:00', '.5-03:00'])}",
    "tons": lambda draw: draw.choice([0.1 + 0.2, -0.0, 3, 12.5, 1e-7]),
    "crew": lambda draw: draw.randrange(-1, 9),
    "afloat": lambda draw: draw.random() < 0.5,
    "rig": lambda draw: draw.choice(["sloop", "ketch"]),
    "berths": lambda draw: [_berth(draw) for _ in range(draw.randrange(3))],
    "keeper": lambda draw: {"name": _text(draw), "since": "2024-02-29"},
    "note": lambda draw: draw.choice([_text(draw), draw.choice(LOOK_ALIKES)]),
    "Note": lambda draw: _text(draw),
    "draughts": lambda draw: draw.choice([[], [], [draw.randrange(9), 1.5]]),
}
ITEM: dict[str, Callable[[random.Random], Any]] = {
    "priority": lambda draw: draw.choice(["low", "high", "critical"]),
    "assignee": lambda draw: _text(draw),
    "due": lambda draw: f"2026-01-{draw.randrange(10, 29)}T10:00:00{draw.choice(['Z', '+02:00'])}",
    "put_off": lambda draw: f"2026-02-{draw.randrange(10, 29)}",
    "health": lambda draw: draw.choice(["on-track", "at-risk"]),
}


def _text(draw: random.Random) -> str:
    return f"{draw.choice(TEXTS)} {draw.randrange(50)}"


def _berth(draw: random.Random) -> str | None:
    """A text for a list, or what Python refuses there in a filed register: a text that YAML reads as a key, and nothing."""
    if draw.random() < 0.1:
        return draw.choice([None, "?pier"])
    return draw.choice([_text(draw), draw.choice(LOOK_ALIKES)])


def _some(draw: random.Random, fields: dict[str, Callable[[random.Random], Any]]) -> dict[str, Any]:
    chosen = draw.sample(sorted(fields), draw.randrange(1, 5))
    return {name: None if draw.random() < 0.1 else fields[name](draw) for name in chosen}


class Clock:
    """The time of both writers. It goes on by seconds, and jumps by days in either direction."""

    def __init__(self, draw: random.Random, monkeypatch: pytest.MonkeyPatch) -> None:
        self._draw, self.now_ns = draw, 1_790_000_000 * 10**9
        clock = self

        class Shown(type(dt.datetime)):
            def __instancecheck__(cls, value: object) -> bool:
                return isinstance(value, dt.datetime)

        class Stopped(dt.datetime, metaclass=Shown):
            @classmethod
            def now(cls, tz: dt.tzinfo | None = None) -> dt.datetime:
                return dt.datetime.fromtimestamp(clock.now_ns // 10**9, tz)

        for module in (record_inputs, writer):  # The first judges the time that a caller states.
            monkeypatch.setattr(module, "dt", SimpleNamespace(**{**vars(dt), "datetime": Stopped}))
        monkeypatch.setattr(write, "timestamp", self.text)

    def text(self, back_ns: int = 0) -> str:
        return dt.datetime.fromtimestamp((self.now_ns - back_ns) // 10**9, dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def goes_on(self) -> None:
        if self._draw.random() < 0.1:
            self.now_ns += self._draw.choice([-9, -2, 2, 9]) * DAY_NS
        else:
            self.now_ns += self._draw.randrange(3) * 10**9

    def when(self, stated: list[str]) -> dict[str, str]:
        """The time that a call states: none, a new one in the past, one that an earlier call stated, or a later one."""
        kind = self._draw.choice(["none", "past", "past", "past", "equal", "equal", "future"])
        if kind == "none" or kind == "equal" and not stated:
            return {}
        if kind == "equal":
            return {"effective_at": self._draw.choice(stated)}
        text = self.text(DAY_NS * (-1 if kind == "future" else self._draw.randrange(1, 40)))
        stated.append(text if self._draw.random() < 0.7 else text[:10])
        return {"effective_at": stated[-1]}


@pytest.mark.parametrize("seed", range(3))
def test_python_verifies_every_history_that_both_wrote(vault_root, store, client, grant, tmp_path, monkeypatch, seed):  # noqa: F811
    """Catches an event whose hash Python derives otherwise from the stored rows, a link that Python cannot follow, a
    save that stands although Python's next one refuses its history, a value that Python refuses, and a row with another time
    than the clock's."""
    draw = random.Random(seed)  # noqa: S311
    if is_filed := seed != 1:
        monkeypatch.setattr(records, "require_store_storage", lambda _manifest: None)  # no call makes such a register any more
    clock, stated, refused, gone = Clock(draw, monkeypatch), [], [], []
    (tmp_path / "journal").mkdir()
    made: Counter[tuple[str, str]] = Counter()
    given_back: Counter[str] = Counter()
    spared: list[str] = []  # what the engine gave back and Python made all the same

    def missed() -> set[str]:
        """What the engine has not saved yet. Chance alone leaves a rare one out of a short history."""
        return {"add", "edit", "repair", "add plan", "edit plan", "take back", "bring back", "correct"} - {
            what for by, what in made if by == "engine"}

    def asked(command: str, args: dict[str, Any]) -> save_protocol.SaveReply:
        assert grant() is None
        given = dataclasses.replace(
            save_protocol.Given.here(request_id=str(uuid.uuid4()), receipt_id=None), at_ns=clock.now_ns,
            turn_ns=clock.now_ns, day=dt.date.fromtimestamp(clock.now_ns // 10**9).isoformat())
        return engine_asked(vault_root, client, store, command, args, given=given)

    def rows(query: str, *args: Any) -> list[Any]:
        with closing(sqlite3.connect(f"{store[0].as_uri()}?mode=ro", uri=True)) as conn:
            return conn.execute(query, args).fetchall()

    def verified() -> None:
        with closing(sqlite3.connect(f"{store[0].as_uri()}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            chain.verify_store_chain(conn)
            for (collection_id,) in conn.execute("SELECT collection_id FROM collections").fetchall():
                history.verify(conn, collection_id)

    def representable() -> None:
        """Python would have taken each value of the last save. The chain says nothing of that: it follows what is stored."""
        with closing(sqlite3.connect(f"{store[0].as_uri()}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            for path, text, row_id in conn.execute(
                    "SELECT c.manifest_path, m.manifest_text, i.row_id FROM items i JOIN collections c USING (collection_id) "
                    "JOIN collection_manifests m USING (collection_id, manifest_version) JOIN audit_effects e USING (item_key) "
                    "WHERE e.txn_id = (SELECT max(txn_id) FROM txns)").fetchall():
                manifest, issues = structured_collections.parse_manifest_bytes(vault_root, path, text.encode()), []
                if manifest.storage.strategy == structured_collections.MARKDOWN_ITEMS_STORAGE:
                    records._collect_round_trip_issues(manifest, typed_storage.item_values(conn, row_id), issues)
                assert not issues, issues

    async def shown(held: str) -> None:
        """Wait for the page of a refused row, without which the engine does not go on from it."""
        for _ in range(300):
            if rows("SELECT 1 FROM projection_state WHERE kind='held' AND path LIKE '%/'||?||'.md' AND state='current' "
                    "AND pending_sha256 IS NULL", held):
                return
            await asyncio.sleep(0.05)
        raise AssertionError("the page of a refused row was never published")

    async def run() -> None:
        async with Client(server_module.build_server(require_auth=False)) as server:
            await collection(server, WORKS, FILED if is_filed else REGISTER, [{"vessel": "Eider", "crew": 1}])
            await plans(server)
            await call(server, "add_plan_item", {"collection": "Harbor plan", "why": HARBOR_WHY, "item": {"title": "Survey the piles"}})

            async def row(tool: str, name: str) -> dict[str, Any]:
                found = (await call(server, tool, {"collection": name}))["rows"]
                return draw.choice(sorted(found, key=lambda row: row["id"]))

            async def drawn() -> tuple[str, str, dict[str, Any]]:
                what = draw.choice(["add"] * 3 + ["edit"] * 5 + ["refuse"] * 4 + ["add plan"] * 2 + ["edit plan"] * 2 + ["take back"] * 3
                                   + ["throw away"] * 2 + ["correct"] * 4)
                (present,), = rows("SELECT count(*) FROM items JOIN collections USING (collection_id) WHERE manifest_path LIKE '%/Harbor works/%'")
                if what == "throw away" and not refused or what == "take back" and present < 3:
                    what = "add"
                if what == "throw away":
                    command, args, held = refused.pop()
                    await shown(held)
                    return what, "change_records", {"operation": "records.discard", "arguments": {
                        "collection": args["collection"], "why": HARBOR_WHY, "held": held}}
                if refused and draw.random() < 0.6:
                    command, args, held = refused.pop()
                    await shown(held)
                    mend = {"changes" if command == "edit_record" else "item": {**_some(draw, VESSEL), "crew": 4}}
                    return "repair", command, {**args, **mend, "held": held, **clock.when(stated)}
                if "plan" in what:
                    args = {"collection": "Harbor plan", "why": HARBOR_WHY}
                    if what == "add plan":
                        return what, "add_plan_item", {**args, "item": {"title": _text(draw), **_some(draw, ITEM)}}
                    changed = {"status": draw.choice(["waiting", "cancelled"])} if draw.random() < 0.4 else {}
                    return what, "edit_plan_item", {
                        **args, "plan_item": (await row("query_plan_items", "Harbor plan"))["id"], "changes": _some(draw, ITEM), **changed}
                args = {"collection": "Harbor works", "why": HARBOR_WHY, **clock.when(stated)}
                values = _some(draw, VESSEL) | ({"crew": "many"} if what == "refuse" else {})
                if what == "take back":
                    found = await row("query_records", "Harbor works")
                    gone.append(found["vessel"])
                    return what, "change_records", {"operation": "records.retract", "arguments": {
                        "collection": "Harbor works", "why": HARBOR_WHY, "item_id": found["id"]}}
                if what == "correct":
                    found = await row("query_records", "Harbor works")
                    head = found["id"].partition(".")[0]
                    (key,) = [key for (key,) in rows("SELECT item_key FROM items") if page_ids.part_head(key) == head]
                    writes = rows("SELECT t.transition_id FROM txns t JOIN audit_effects e USING (txn_id) WHERE e.item_key=? "
                                  "ORDER BY t.txn_id", key)
                    # One field, because a write seldom gave the two that are drawn.
                    one = dict([draw.choice(sorted(values.items()))])
                    return what, "edit_record", {
                        **args, "record": found["id"], "options": {"corrects": draw.choice(writes)[0]},
                        "changes": {} if "effective_at" in args and draw.random() < 0.6 else one}
                if gone and what == "add":
                    return "bring back", "add_record", {**args, "item": {**values, "vessel": gone.pop()}}
                if what == "add" or draw.random() < 0.2:
                    return what, "add_record", {**args, "item": {"vessel": _text(draw), **values}}
                return what, "edit_record", {**args, "record": (await row("query_records", "Harbor works"))["id"], "changes": values}

            for number in range(3 * SAVES):
                if number >= SAVES and not missed():
                    break
                clock.goes_on()
                what, command, args = await drawn()
                before = rows("SELECT coalesce(max(txn_id), 0) FROM txns"), {held for (held,) in rows("SELECT held_id FROM held_candidates")}
                by, asked_first = "engine" if draw.random() < 0.8 else "python", False
                if by == "engine":
                    reply = await asyncio.to_thread(asked, command, args)
                    assert reply.status != save_protocol.UNSETTLED, reply
                    if reply.status == save_protocol.REFUSED:
                        by, asked_first = "python", True
                        given_back[reply.reason] += 1
                if by == "python":
                    await server.call_tool(public_tool(command), args, raise_on_error=False)
                after = {held for (held,) in rows("SELECT held_id FROM held_candidates")}
                for held in sorted(after - before[1]):
                    refused.append((command, {name: args[name] for name in args if name in ("collection", "why", "record")}, held))
                try:
                    verified()
                    representable()
                    if rows("SELECT coalesce(max(txn_id), 0) FROM txns") != before[0]:
                        made[by, what] += 1
                        if asked_first:
                            spared.append(f"{what} {json.dumps(args)}")
                        assert rows("SELECT committed_at FROM txns ORDER BY txn_id DESC LIMIT 1") == [(clock.text(),)]
                    elif before[1] - after:  # the chain says nothing of a refused row that is thrown away
                        made[by, what] += 1
                except (AssertionError, chain.StoreChainError) as error:
                    raise AssertionError(f"save {number} of seed {seed}, by {by}: {what}, {command} {args!r}") from error

    asyncio.run(run())
    print(f"seed {seed}: {dict(made)}, given back {dict(given_back)}, and Python made", *spared, sep="\n  ")
    assert not missed()
    assert sum(count for (by, _what), count in made.items() if by == "engine") >= SAVES / 4
    # Python saves what the engine gives back for its own wrong rows, so only the reason shows that fault.
    assert "store_error" not in given_back
