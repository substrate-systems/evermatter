"""A review of the rare reads of the read engine: addresses, listings, links and names, and datasets.

Python is the oracle. For the same store and the same call the engine gives Python's reply byte for byte with one record
for each page that the reply names or rests on, or it refuses by a name and Python answers. The first tests hold what the
review found wrong, and their docstrings say what a person would see. The next ones hold what no other test noticed when
the code was changed on purpose. The last one makes a vault from a fixed seed, changes it by saves, corrections, moves and
removals while one engine runs, and asks both sides.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_RR1.py`` runs them. A longer run:
``REVIEW_RR1_SECONDS`` and ``REVIEW_RR1_SEED``. ``REVIEW_RR1_REPORT`` names a file for what it compared.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import sqlite3
import time
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest
from test_address_parity import page as source_page
from test_address_parity import sha
from test_connect_parity import (  # noqa: F401
    Side,
    built_engine,
    coordinator_url,
    engine,
    page,
    release,
    run,
    runtime_dir,
    side,
)
from test_read_page_parity import SURFACE, engine_read, owner_frame

from evermatter import add as add_module
from evermatter import (
    capabilities,
    commands,
    memory_refs,
    read_engine_address_state,
    read_engine_browse_state,
    read_engine_dataset_state,
    schema,
    vault,
)
from evermatter.collection_store import connection
from evermatter.vault_store import media as store_media

SECONDS = float(os.environ.get("REVIEW_RR1_SECONDS", "12"))
SEED = int(os.environ.get("REVIEW_RR1_SEED", "41"))

pytestmark = pytest.mark.timeout(400 + 3 * SECONDS)

TIDE = "https://harbour.example/tide"


def state(root: Path, op: str) -> dict:
    """The part of the frame that the operation reads beside `read`."""
    return {
        "address": read_engine_address_state.address_frame_state,
        "browse": read_engine_browse_state.browse_frame_state,
        "dataset": read_engine_dataset_state.dataset_frame_state,
    }[op](root)


async def asked(side: Side, op: str, args: dict, **frame):  # noqa: F811
    """The engine's answer to one call of any of the four operations."""
    if op == "connect":
        return await side.ask(args, **frame)

    def ask():
        return engine_read(side.engine, side.root, args, op, state=lambda sent: {**sent, op: state(side.root, op)}, **frame)

    return await asyncio.to_thread(ask)


async def told(side: Side, op: str, args: dict) -> dict:  # noqa: F811
    """Python's reply, as it leaves."""
    def ask() -> dict:
        with capabilities.active_surface(SURFACE):
            if op == "connect":
                return commands.op_connect_memory(side.root, **args)
            if op == "address":
                return commands.op_inspect_source_url(side.root, **args)
            return (commands.op_browse_memory if op == "browse" else commands.op_query_dataset)(side.root, **args)

    return json.loads(json.dumps(await asyncio.to_thread(ask)))


def stored(side: Side) -> dict[str, int]:  # noqa: F811
    """The revision of each page of the store."""
    with closing(sqlite3.connect(f"file:{connection.store_path(side.root)}?mode=ro", uri=True)) as store:
        return dict(store.execute("SELECT path, revision FROM store_pages"))


async def recorded(side: Side, op: str, args: dict) -> tuple[dict, set[str]]:  # noqa: F811
    """Python's reply, once the engine gave the same one, and the pages that the engine's records name."""
    served, oracle = await asked(side, op, args), await told(side, op, args)
    assert (served.status, served.reason) == ("served", None), args
    assert json.dumps(served.reply) == json.dumps(oracle), args
    side.served += 1
    return oracle, {record["path"] for record in served.records}


def person(at: int, title: str, kind: str = "person", **front) -> str:
    return page(at, title, type="entity", status="active", entity_type=kind, **front)


# --- what the review found wrong -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("named", ["by its title", "as an entity"])
def test_the_page_whose_links_are_listed_has_a_record(side, named):  # noqa: F811
    """A person asks who links to `Lamp alone`. The reply names that page's path, and its header, its title and its kind
    decide what is listed. The door decides by the records: without one it would release the path of a page that was
    withheld a moment ago, and never ask about it."""
    lamp, quill = f"{side.notes}/Lone lamp.md", f"{side.base}Entities/People/Rowan Quill.md"
    pages = {
        lamp: page(1, "Lamp alone"),
        quill: person(2, "Rowan Quill"),
        f"{side.notes}/Willow plan.md": page(3, "Willow plan", "Beside [[Lone lamp]].\n\nSee [[Rowan Quill]]."),
    }

    async def scenario():
        await side.fill(pages)
        target, path = ("Lamp alone", lamp) if named == "by its title" else ("Rowan Quill", quill)
        oracle, records = await recorded(side, "connect", {"operation": "inbound-links", "target": target})
        assert (oracle["target"], oracle["count"]) == (path, 1)
        assert f"{side.notes}/Willow plan.md" in records
        assert path in records, "the page that the reply is about has no record"

    run(side, scenario)


def test_a_page_that_only_decides_which_links_count_has_a_record(side):  # noqa: F811
    """`Willow plan` links to `Lone lamp`, a name that two pages have, and to `Old lamp`, a place that the asked page left
    and another page took. So neither link counts, and the reply says 0 because of two pages that it does not name. A page
    outside the managed folder takes a name too, and the store does not hold it."""
    lamp, old, other = f"{side.notes}/Lone lamp.md", f"{side.notes}/Old lamp.md", f"{side.notes}/Old shelf/Lone lamp.md"
    bell, outside = f"{side.notes}/Quay bell.md", "Outside/Quay bell.md"
    pages = {
        lamp: page(1, "Lamp alone", moved_from=[{"path": old}]),
        old: page(2, "Lamp of old"),
        other: page(3, "Lamp on the shelf"),
        f"{side.notes}/Willow plan.md": page(4, "Willow plan", "Beside [[Lone lamp]].\n\nBelow [[Old lamp]].\n\nBy [[Quay bell]]."),
        bell: page(5, "Bell of the quay"),
        outside: page(6, "Bell of the harbour"),
    }

    async def scenario():
        await side.fill(pages)
        oracle, records = await recorded(side, "connect", {"operation": "inbound-links", "target": lamp})
        assert (oracle["target"], oracle["count"]) == (lamp, 0)
        assert records >= {lamp, old, other}, "a page that decides which links count has no record"
        oracle, records = await recorded(side, "connect", {"operation": "inbound-links", "target": bell})
        assert (oracle["target"], oracle["count"]) == (bell, 0)
        assert records == {bell, outside}
        assert (outside in stored(side)) is not side.nested

    run(side, scenario)


@pytest.mark.parametrize("target", ["Lone lamp", "Lone lamp.md"])
def test_each_page_of_a_bare_name_has_a_record(side, target):  # noqa: F811
    """A person asks who links to the file name `Lone lamp`, which is no page's title. The reply names no page of that name,
    and yet Python lets each of them decide: a name of one entity brings mentions, and of two pages none."""
    lamp, other = f"{side.notes}/Lone lamp.md", f"{side.base}Entities/Places/Lone lamp.md"
    plan = f"{side.notes}/Willow plan.md"

    async def scenario():
        await side.fill({lamp: page(1, "Lamp alone"), plan: page(2, "Willow plan", "Beside [[Lone lamp]].")})
        oracle, records = await recorded(side, "connect", {"operation": "inbound-links", "target": target})
        assert (oracle["count"], records) == (1, {lamp, plan}), "the page of the name has no record"
        await side.fill({other: person(3, "Lamp of the pier", "place")})
        oracle, records = await recorded(side, "connect", {"operation": "inbound-links", "target": target})
        assert "derived_mentions" not in oracle and records >= {lamp, other}, "a page that takes the name has no record"

    run(side, scenario)


def test_an_entity_that_the_reply_only_counts_has_a_record(side):  # noqa: F811
    """A person asks who `Rowan Quill` is, with room for one answer. The reply says that the name is ambiguous and that one
    more was left out. That second page decides both: without a record the reply tells of a page that the door never
    decided on."""
    one, two = f"{side.base}Entities/People/Rowan Quill.md", f"{side.base}Entities/Organizations/Quill works.md"
    pages = {one: person(1, "Rowan Quill"), two: person(2, "Quill works", "organization", aliases=["Rowan Quill"])}

    async def scenario():
        await side.fill(pages)
        oracle, records = await recorded(side, "connect", {"operation": "resolve-entity", "name": "Rowan Quill", "limit": 1})
        assert (oracle["status"], oracle["omitted_candidate_count"]) == ("ambiguous", 1)
        assert records == {one, two}, "the page that makes the name ambiguous has no record"

    run(side, scenario)


def test_each_page_that_a_relation_is_counted_on_has_a_record(side):  # noqa: F811
    """Seven notes use the label `hangs_above`, which the registry lacks. The reply counts seven and shows five places. An
    eighth note has another such label, for which the reply has no room, so it only counts two labels. The door must learn
    of all eight notes."""
    names = ("willow", "aspen", "rowan", "birch", "maple", "cedar", "alder")
    pages = {f"{side.notes}/{name} plan.md": page(at, f"{name} plan", "- hangs_above: [[Lone lamp]]") for at, name in enumerate(names, 2)}
    pages[f"{side.notes}/quay plan.md"] = page(9, "quay plan", "- moors_at: [[Lone lamp]]")

    async def scenario():
        await side.fill({f"{side.notes}/Lone lamp.md": page(1, "Lone lamp"), **pages})
        args = {"operation": "resolve-relation", "requested_relation": "hangs above", "limit": 1}
        oracle, records = await recorded(side, "connect", args)
        [label] = [row for row in oracle["unregistered_pressure"] if row["raw_relation"] == "hangs_above"]
        assert (label["count"], len(label["examples"]), oracle["observations"]["total"]) == (7, 5, 2)
        assert records == set(pages), "a counted page has no record"

    run(side, scenario)


@pytest.mark.parametrize("name", [
    "1234_678123441238123123456789012", "+2345678123441238123123456789012", "0x345678123441238123123456789012",
    "\u0661\u0662\u0663\u0664\u0665\u0666\u0667\u0668123441238123123456789012", "\x1c12345678123441238123123456789012",
], ids=["underscore", "sign", "prefix", "other digits", "separator"])
def test_a_receipt_silences_its_source_in_each_spelling_that_python_reads(side, name):  # noqa: F811
    """A corrected Source stays silent whatever the spelling of its receipt's file name, since a copied or restored receipt
    must not let the old text speak. Python reads the name with `uuid.UUID`, which takes more than hexadecimal digits. The
    engine reads the same name, or it leaves the call to Python."""
    identity = memory_refs.normalize_id(name)
    assert identity is not None and identity != name

    async def scenario():
        await side.fill({f"{side.base}Sources/Harbour Session/willow tide.md": source_page(TIDE, identity=identity)})
        assert (await recorded(side, "address", {"url": TIDE}))[0]["count"] == 1
        folder = side.root / f"{side.base}_Sources/corrections"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.json").write_text("{}", encoding="utf-8")
        assert (await told(side, "address", {"url": TIDE}))["count"] == 0
        served = await asked(side, "address", {"url": TIDE})
        assert served.reply["count"] == 0 if served.served else served.reason == "replaced", "the replaced Source speaks"

    run(side, scenario)


def test_a_dataset_call_with_many_columns_ends_in_its_budget(side):  # noqa: F811
    """A call names 60,000 columns of a table with one row, in less than a megabyte. Python answers at once, and so must the
    engine: a closing of the store, which each hand-over of it needs, waits for a call that holds its read window."""
    rel = f"{side.base}Evidence/Harbour/tool shelves.csv"
    args = {"path": rel, "limit": 1, "columns": [f"shelf {at}" for at in range(60_000)]}
    budget = 2.0

    async def scenario():
        (side.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (side.root / rel).write_text("tool,shelf\nplane,4\n", encoding="utf-8")
        assert (await recorded(side, "dataset", {"path": rel}))[0]["total_rows"] == 1
        started = time.monotonic()
        await told(side, "dataset", args)
        assert time.monotonic() - started < budget, "Python answers in time"
        started = time.monotonic()
        served = await asked(side, "dataset", args, budget_ms=lambda _given: int(budget * 1000))
        took = time.monotonic() - started
        assert took < 2 * budget, f"the engine worked for {took:.1f} s on a call of {budget} s"
        assert (served.status, served.reason) == ("served", None)
        twice = {**args, "columns": ["tool", *args["columns"][:20], "tool", "shelf 0"]}
        assert (await recorded(side, "dataset", twice))[0]["rows"] == [{"tool": "plane"} | dict.fromkeys(args["columns"][:20])]

    run(side, scenario)


@pytest.mark.parametrize("args", [
    {"columns": ["tool"] * 100_001}, {"filters": [{"column": "tool", "op": "in", "value": ["plane"] * 100_000}]},
], ids=["columns", "values"])
def test_a_dataset_call_that_names_too_much_is_left_to_python(side, args):  # noqa: F811
    """The engine reads all that a call names before it first looks at its clock, so it takes no call without a bound."""
    rel = f"{side.base}Evidence/Harbour/tool shelves.csv"

    async def scenario():
        (side.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (side.root / rel).write_text("tool,shelf\nplane,4\n", encoding="utf-8")
        assert (await recorded(side, "dataset", {"path": rel}))[0]["total_rows"] == 1
        served = await asked(side, "dataset", {"path": rel, **args})
        assert (served.status, served.reason) == ("not_served", "args_unported")

    run(side, scenario)


# --- what no other test noticed when the code was changed on purpose ----------------------------------------------------


@pytest.mark.parametrize("op", ["browse", "dataset", "connect", "address"])
def test_a_policy_that_lands_during_the_call_is_noticed(side, op):  # noqa: F811
    """A person withholds a page while a long listing or a long table is read. The reply must not leave as if no policy were
    there. Each operation looks for a policy when it begins and again when it is done. The vault grows until a call lasts
    long enough, and only a policy that came in the middle of one counts, so the speed of the machine decides nothing."""
    rel = f"{side.base}Evidence/Harbour/tool shelves.csv"
    lamp = f"{side.notes}/Lone lamp.md"
    args = {
        "browse": {"path": f"{side.base}Loose", "mode": "list", "recursive": True},
        "dataset": {"path": rel, "aggregate": "profile"},
        "connect": {"operation": "inbound-links", "target": lamp},
        "address": {"url": TIDE},
    }[op]
    receipts, policy = f"{side.base}_Sources/corrections", side.root / f"{side.base}_Governance/policy.yaml"

    def grow(size: int) -> None:
        """More rows of the table, files of the folder, or receipts. The engine looks for the Source of each receipt, and here
        no page has the identity of one."""
        if op == "dataset":
            rows = f"{'plane,4,' * 20}\n" * size
            (side.root / rel).write_text(",".join(f"tool {at}" for at in range(40)) + "\n" + rows, encoding="utf-8")
            return
        for at in range(size):
            if op == "browse":
                (side.root / f"{side.base}Loose/slip {at}.txt").write_text("x", encoding="utf-8")
            else:
                (side.root / receipts / f"{uuid.UUID(int=(1 << 100) + at, version=4)}.json").touch()

    def request(frame: dict):
        started = time.monotonic()
        return side.engine.request(op, args, **frame), started, time.monotonic()

    async def scenario():
        for file in (rel, f"{side.base}Loose/none.txt", f"{receipts}/none.json"):
            (side.root / file).parent.mkdir(parents=True, exist_ok=True)
        if op in ("connect", "address"):
            await side.fill({lamp: page(1, "Lone lamp"), f"{side.notes}/Willow plan.md": page(2, "Willow plan", "See [[Lone lamp]]."),
                             f"{side.base}Sources/Harbour Session/willow tide.md": source_page(TIDE)})

        async def lasting() -> tuple[dict, float]:
            """A frame that the engine serves, and how long it takes for it at the least."""
            frame = await asyncio.to_thread(owner_frame, side.root)
            if op == "connect":
                frame["state"] = await asyncio.to_thread(side.state, frame["state"])
            else:
                frame["state"][op] = await asyncio.to_thread(state, side.root, op)
            calls = [await asyncio.to_thread(request, frame) for _ in range(3)]
            assert {(served.status, served.reason) for served, _, _ in calls} == {("served", None)}
            return frame, min(ended - started for _, started, ended in calls)

        size = {"dataset": 4_000, "browse": 6_000}.get(op, 40_000)
        for _ in range(4):
            await asyncio.to_thread(grow, size)
            oracle, _ = await recorded(side, op, args)
            assert op in ("browse", "dataset") or oracle["count"] == 1
            if (await lasting())[1] > 0.05:
                break
            size *= 2
        landed = 0
        for attempt in range(12):
            frame, took = await lasting()
            call = asyncio.create_task(asyncio.to_thread(request, frame))
            await asyncio.sleep(took * (0.3 + attempt % 3 / 10))
            policy.parent.mkdir(exist_ok=True)
            policy.write_text("x: 1\n", encoding="utf-8")
            at = time.monotonic()
            served, started, ended = await call
            policy.unlink()
            if (served.status, served.reason) == ("not_served", "governance"):
                landed += started < at
            else:
                assert at > started + 0.7 * (ended - started), f"{op} did not notice the policy: {served.status} {served.reason}"
            if landed == 3:
                break
        assert landed == 3, f"the policy came in the middle of {landed} of 12 calls, of {took:.3f} s"

    run(side, scenario)


@pytest.mark.parametrize("restored", [False, True], ids=["as it lands", "with the folder's old time"])
def test_a_receipt_that_comes_after_a_long_rest_silences_its_source(side, restored):  # noqa: F811
    """The engine keeps the list of receipts once their folder has rested for two seconds. A receipt that comes later must
    silence its Source all the same, also when a sync tool puts the old time back on the folder."""
    first, second = (str(uuid.UUID(int=at, version=4)) for at in (71, 72))
    source = f"{side.base}Sources/Harbour Session"

    async def scenario():
        await side.fill({f"{source}/willow tide.md": source_page(TIDE, identity=first),
                         f"{source}/aspen tide.md": source_page(TIDE, identity=second)})
        folder = side.root / f"{side.base}_Sources/corrections"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{first}.json").write_text("{}", encoding="utf-8")
        await asyncio.sleep(2.2)
        for _ in range(2):
            assert (await recorded(side, "address", {"url": TIDE}))[0]["count"] == 1
        before = folder.stat()
        (folder / f"{second}.json").write_text("{}", encoding="utf-8")
        if restored:
            os.utime(folder, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert (await recorded(side, "address", {"url": TIDE}))[0]["count"] == 0

    run(side, scenario)


def test_a_source_that_only_keeps_the_file_has_a_record(side):  # noqa: F811
    """A person asks for an address that no Source holds, with a file that one Source keeps. The reply names that Source, so
    the door must learn of it."""
    kept = f"{side.base}Sources/Harbour Session/willow plan"

    async def scenario():
        (side.root / kept).parent.mkdir(parents=True, exist_ok=True)
        (side.root / f"{kept}.bin").write_bytes(b"pier plan")
        await side.fill({f"{kept}.md": source_page(TIDE, evidence_file=f"{kept}.bin", binary_sha256=sha(b"pier plan"))})
        oracle, records = await recorded(side, "address", {"url": "https://harbour.example/none", "sha256": sha(b"pier plan")})
        assert (oracle["count"], oracle["same_bytes"]["path"]) == (0, f"{kept}.md")
        assert records == {f"{kept}.md"}

    run(side, scenario)


def test_a_source_whose_stored_bytes_are_damaged_is_left_to_python(side):  # noqa: F811
    """A row whose bytes do not match their stamp says nothing about the page."""
    async def scenario():
        path = f"{side.base}Sources/Harbour Session/willow tide.md"
        await side.fill({path: source_page(TIDE)})
        await recorded(side, "address", {"url": TIDE})
        with closing(sqlite3.connect(connection.store_path(side.root), timeout=30)) as store:
            store.execute("UPDATE store_pages SET sha256 = ? WHERE path = ?", ("0" * 64, path))
            store.commit()
        served = await asked(side, "address", {"url": TIDE})
        assert (served.status, served.reason) == ("not_served", "page_unported")

    run(side, scenario)


def test_a_listed_file_that_the_store_does_not_know_has_a_record(side):  # noqa: F811
    """A listing names each file of a folder, also one that only lies on the disk. The door must learn of that one too."""
    async def scenario():
        folder = f"{side.base}Loose shelf"
        (side.root / folder).mkdir()
        for name in ("willow list.txt", "aspen list.bin"):
            (side.root / folder / name).write_text("x", encoding="utf-8")
        oracle, records = await recorded(side, "browse", {"path": folder, "mode": "list"})
        assert len(oracle["entries"]) == 2
        assert records == {f"{folder}/willow list.txt", f"{folder}/aspen list.bin"}

    run(side, scenario)


def test_an_empty_file_that_an_overview_names_has_a_record(side):  # noqa: F811
    """An overview names each empty file as one to look at. It is no sample, none of the largest and none of the oldest, so
    only its place in that list can tell the door of it."""
    folder = f"{side.base}Loose shelf"

    async def scenario():
        (side.root / folder).mkdir()
        for at in range(30):
            (side.root / folder / f"slip {at:02}.txt").write_text("x", encoding="utf-8")
            os.utime(side.root / folder / f"slip {at:02}.txt", (1_700_000_000 + at,) * 2)
        (side.root / folder / "quiet shelf.txt").write_text("", encoding="utf-8")
        oracle, records = await recorded(side, "browse", {"path": folder, "samples": 0})
        shown = [*oracle["largest"], *oracle["oldest_unmodified"]]
        assert oracle["junk"]["zero_byte"] and not any("quiet shelf" in row["path"] for row in shown)
        assert f"{folder}/quiet shelf.txt" in records

    run(side, scenario)


def test_a_folder_that_holds_only_unsaved_pages_is_listed_as_python_lists_it(side):  # noqa: F811
    """A page file that the store never took is no page, and a folder with nothing else in it is not shown."""
    folder = f"{side.base}Loose shelf"

    async def scenario():
        for name in ("Willow box/aspen page.md", "Rowan box/quill list.txt"):
            (side.root / folder / name).parent.mkdir(parents=True, exist_ok=True)
            (side.root / folder / name).write_text("x", encoding="utf-8")
        for recursive in (False, True):
            oracle, _ = await recorded(side, "browse", {"path": folder, "mode": "list", "recursive": recursive})
            assert [row["name"] for row in oracle["entries"] if row["type"] == "directory"] == ["Rowan box"]

    run(side, scenario)


@pytest.mark.parametrize("moving", ["a file", "a folder"])
def test_an_entry_that_changes_during_the_listing_is_left_to_python(side, moving):  # noqa: F811
    """A sync tool writes to an entry while a long folder is listed. What the first look saw is no longer what lies there,
    so the engine must not show the two as one."""
    folder = f"{side.base}Loose shelf"

    async def scenario():
        box = side.root / folder / "aspen box"
        box.mkdir(parents=True)
        for at in range(3_000):
            (side.root / folder / f"slip {at}.txt").write_text("x", encoding="utf-8")
        args = {"path": folder, "mode": "list", "limit": 1000}
        await recorded(side, "browse", args)
        stop = asyncio.Event()

        def move() -> None:
            at = 0
            while not stop.is_set():
                at += 1
                if moving == "a file":
                    with (side.root / folder / "slip 1.txt").open("a", encoding="utf-8") as file:
                        file.write("x")
                else:
                    (box / f"slip {at}.txt").write_text("x", encoding="utf-8")
                time.sleep(0.002)

        mover = asyncio.create_task(asyncio.to_thread(move))
        try:
            answers = [await asked(side, "browse", args) for _ in range(4)]
        finally:
            stop.set()
            await mover
        assert {(served.status, served.reason) for served in answers} == {("not_served", "name_unresolved")}

    run(side, scenario)


def test_a_page_that_only_names_an_entity_has_a_record(side):  # noqa: F811
    """Two notes say `Rowan Quill` without a link. The reply has room for one and says that there are more, so the door must
    learn of both."""
    quill, plan, later = f"{side.base}Entities/People/Rowan Quill.md", f"{side.notes}/Willow plan.md", f"{side.notes}/Zinnia bell.md"

    async def scenario():
        await side.fill({quill: person(1, "Rowan Quill"), plan: page(2, "Willow plan", "At noon Rowan Quill rang the bell."),
                         later: page(3, "Zinnia bell", "Rowan Quill rang it.")})
        oracle, records = await recorded(side, "connect", {"operation": "inbound-links", "target": quill, "limit": 1})
        mentions = oracle["derived_mentions"]
        assert ([row["path"] for row in mentions["mentions"]], mentions["continuation"]) == ([plan], plan)
        assert records == {quill, plan, later}

    run(side, scenario)


def test_each_entity_that_the_reply_shows_has_a_record(side):  # noqa: F811
    """Two entities answer to one name, and both are shown."""
    one, two = f"{side.base}Entities/People/Rowan Quill.md", f"{side.base}Entities/Organizations/Quill works.md"
    pages = {one: person(1, "Rowan Quill"), two: person(2, "Quill works", "organization", aliases=["Rowan Quill"])}

    async def scenario():
        await side.fill(pages)
        oracle, records = await recorded(side, "connect", {"operation": "resolve-entity", "name": "Rowan Quill"})
        assert {row["path"] for row in oracle["candidates"]} == records == {one, two}

    run(side, scenario)


def test_an_entity_whose_file_is_gone_is_left_to_python(side):  # noqa: F811
    """The folder of the entities holds one file fewer than the store has pages. Which of the two is right only Python can
    find out."""
    one, two = f"{side.base}Entities/People/Rowan Quill.md", f"{side.base}Entities/People/Willow Quill.md"

    async def scenario():
        await side.fill({one: person(1, "Rowan Quill"), two: person(2, "Willow Quill")})
        args = {"operation": "resolve-entity", "name": "Willow Quill"}
        await recorded(side, "connect", args)
        (side.root / one).rename(side.root.parent / "aside")
        served = await asked(side, "connect", args)
        assert (served.status, served.reason) == ("not_served", "projection_behind")

    run(side, scenario)


def test_links_are_left_to_python_while_the_custody_of_writes_is_unknown(side):  # noqa: F811
    """A worker that lost sight of a pending write marks it. Until that is settled no reply may claim the whole truth."""
    args = {"operation": "inbound-links", "target": f"{side.notes}/Lone lamp.md"}

    async def scenario():
        await side.fill({f"{side.notes}/Lone lamp.md": page(1, "Lone lamp")})
        await recorded(side, "connect", args)
        served = await asked(side, "connect", args, state=lambda sent: side.state(
            {"read": {**sent["read"], "store": {**sent["read"]["store"], "custody_mark": None}}}))
        assert (served.status, served.reason) == ("not_served", "custody_unknown")

    run(side, scenario)


def test_a_dataset_that_changes_while_it_is_read_is_left_to_python(side):  # noqa: F811
    """A tool rewrites a table in place while the engine reads it. Half of the old rows and half of the new ones are no
    table that anybody saved."""
    rel = f"{side.base}Evidence/Harbour/tool shelves.csv"

    async def scenario():
        small = f"{side.base}Evidence/Harbour/garden beds.csv"
        (side.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (side.root / small).write_text("tool\nplane\n", encoding="utf-8")
        await recorded(side, "dataset", {"path": small})
        # More rows than a call may have: the reading comes first and is all that counts here.
        (side.root / rel).write_text("tool,shelf\n" + "plane,4\n" * 500_000, encoding="utf-8")
        assert (await asked(side, "dataset", {"path": rel})).reason == "args_unported"
        stop = asyncio.Event()

        def rewrite() -> None:
            with (side.root / rel).open("r+b", buffering=0) as file:
                while not stop.is_set():
                    file.seek(11)
                    file.write(b"P")
                    time.sleep(0.0001)

        writer = asyncio.create_task(asyncio.to_thread(rewrite))
        try:
            reasons = [(await asked(side, "dataset", {"path": rel})).reason for _ in range(12)]
        finally:
            stop.set()
            await writer
        assert "identity_mismatch" in reasons, reasons

    run(side, scenario)


def test_a_dataset_whose_page_lies_only_on_the_disk_is_left_to_python(side):  # noqa: F811
    """The page beside a table can bind it to a container that is withheld. One that the store has not taken yet can do so
    too, and the engine does not read it."""
    rel = f"{side.base}Evidence/Harbour/tool shelves.csv"

    async def scenario():
        (side.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (side.root / rel).write_text("tool\nplane\n", encoding="utf-8")
        await recorded(side, "dataset", {"path": rel})
        (side.root / f"{rel}.md").write_text("---\ntitle: A card\n---\n", encoding="utf-8")
        served = await asked(side, "dataset", {"path": rel})
        assert (served.status, served.reason) == ("not_served", "governance")

    run(side, scenario)


# --- the generator -----------------------------------------------------------------------------------------------------

WORDS = ("willow", "Aspen", "rowan", "Birch", "maple", "Tõusu", "潮汐", "Маяк", "Φάρος", "منارة", "Zoë", "cedar")
THINGS = ("plan", "bell", "kettle", "atlas", "lamp", "garden", "Quay", "ladder")
LABELS = ("supports", "hangs_above", "rests-on", "Moors At", "relates_to", "part_of")
VALUES = ("4", "0,5", "<7", "-3", "2024-05", "2024-05-01", "", "tõusu", "潮", "007", "1e5", "9" * 24, "0.1", "true")


class Harbour:
    """One vault that the test changes and asks about."""

    def __init__(self, side: Side, rng: random.Random) -> None:  # noqa: F811
        self.side, self.rng = side, rng
        self.pages: dict[str, str] = {}
        self.titles = [f"{word} {thing}" for word in WORDS for thing in THINGS]
        rng.shuffle(self.titles)
        self.urls = [f"https://harbour.example/{name}" for name in ("tide", "Pier?b=2&a=1", "jõgi", "%C3%A4")]
        self.hashes = [sha(b"no such file")]
        self.tables: list[str] = []
        self.at = 100
        self.tally: Counter = Counter()

    def title(self) -> str:
        return self.rng.choice(self.titles[:14])

    def folder(self) -> str:
        base = self.side.base
        return self.rng.choice((self.side.notes, self.side.notes, f"{self.side.notes}/Old shelf", f"{base}Entities/People",
                                f"{base}Entities/Organizations", f"{base}Sources/Harbour Session"))

    def link(self) -> str:
        path = self.rng.choice([*self.pages, f"{self.title()}.md"]).removesuffix(".md")
        return f"[[{self.rng.choice((path, path.rpartition('/')[2], path.removeprefix(self.side.base)))}{self.rng.choice(('', '', '#Part', '|it'))}]]"

    def body(self) -> str:
        rng = self.rng
        return "\n\n".join(rng.choice((
            lambda: f"{self.link()} beside {self.link()}.", lambda: f"At noon {self.title()} rang.",
            lambda: f"- {rng.choice(LABELS)}: {self.link()}", lambda: f"## Relations\n\n- {rng.choice(LABELS)} {self.link()}",
            lambda: f"```\n{self.link()}\n```", lambda: f"[slip](slip.md) {self.title()}",
        ))() for _ in range(rng.randint(0, 5)))

    def page(self, path: str) -> str:
        rng = self.rng
        self.at += 1
        stem = path.rpartition("/")[2].removesuffix(".md")
        title = stem if rng.random() < 0.7 else self.title()
        if "/Sources/" in f"/{path}":
            extra = {}
            if rng.random() < 0.4:
                data = f"plan {rng.randrange(5)}".encode()
                original = f"{path.removesuffix('.md')}.bin"
                (self.side.root / original).parent.mkdir(parents=True, exist_ok=True)
                (self.side.root / original).write_bytes(data)
                extra = {"evidence_file": json.dumps(original, ensure_ascii=False), "binary_sha256": sha(data)}
                self.hashes.append(sha(data))
            return source_page(rng.choice(self.urls), title=json.dumps(title, ensure_ascii=False), body=f"## Capture\n\n{self.body()}\n\nLow.",
                               identity=str(uuid.UUID(int=rng.getrandbits(128), version=4)), **extra)
        if "/Entities/" in f"/{path}":
            aliases = {"aliases": [self.title() for _ in range(rng.randint(1, 2))]} if rng.random() < 0.5 else {}
            kind = "person" if "People" in path else "organization"
            text = person(self.at, title, kind, **aliases)
            return text if rng.random() < 0.9 else text.replace('"active"', '"archived"')
        front = {"moved_from": [{"path": f"{self.folder()}/{self.title()}.md"}]} if rng.random() < 0.2 else {}
        return page(self.at if rng.random() < 0.9 else None, title, self.body(), **front)

    async def work(self, name: str, work) -> bool:
        """One change as the store lets it. What the service refuses makes no vault."""
        try:
            await asyncio.to_thread(store_media.on_store_thread, self.side.root, work)
        except Exception as refusal:  # noqa: BLE001 - each refusal of the service is only counted
            self.tally[f"{name} refused: {type(refusal).__name__}"] += 1
            return False
        self.tally[name] += 1
        return True

    async def save(self, count: int) -> None:
        batch = {}
        for _ in range(count):
            path = self.rng.choice([*self.pages]) if self.pages and self.rng.random() < 0.25 else f"{self.folder()}/{self.title()}.md"
            if path in self.pages and "/Sources/" in f"/{path}":
                continue
            batch[path] = self.page(path)
        root = self.side.root
        writes = [vault.PlannedWrite(path=root / path, content=text) for path, text in batch.items()]
        if writes and await self.work("saved", lambda: vault.batch_atomic_write(writes, vault_root=root)):
            self.pages |= batch

    async def correct(self) -> None:
        """A person replaces a Source, as the service does it, with a receipt that silences the old one."""
        old = [path for path in self.pages if "/Sources/" in f"/{path}" and "evidence_file" not in self.pages[path]]
        if not old:
            return
        root, path, url = self.side.root, self.rng.choice(old), self.rng.choice(self.urls)
        text = (root / path).read_text(encoding="utf-8") if (root / path).exists() else self.pages[path]
        await self.work("corrected", lambda: add_module.add(
            root, schema.load_source_schema(root), source_type="session", title=f"{self.title()}, corrected", content="The tide is high.",
            url=url, correction={"supersedes": path, "expected_hash": vault.content_hash(text), "reason": "The first text was wrong"}))

    async def remove(self) -> None:
        kept = [path for path in self.pages if "/Sources/" not in f"/{path}"]
        if not kept:
            return
        root, path = self.side.root, self.rng.choice(kept)
        if self.rng.random() < 0.6:
            done = await self.work("removed", lambda: commands.op_delete(
                root, path=path, confirm=True, allow_curated=True, force_orphan=True, force_superseded=True))
        else:
            to = f"{path.rpartition('/')[0]}/{self.title()}.md"
            done = await self.work("moved", lambda: commands.op_move_file(root, old_path=path, new_path=to, allow_curated=True))
            if done:
                self.pages[to] = self.pages[path]
        if done:
            self.pages.pop(path)

    async def table(self) -> None:
        rng = self.rng
        rel = f"{self.side.base}Evidence/Harbour/{rng.choice(('tool shelves', 'garden beds', 'old maps'))}.{rng.choice(('csv', 'json', 'tsv'))}"
        names = rng.sample(("tool", "shelf", "date", "a b", "潮"), rng.randint(1, 4))
        rows = [[rng.choice(VALUES) for _ in names] for _ in range(rng.choice((0, 1, 5, 300)))]
        mark = "\t" if rel.endswith("tsv") else ","
        quoted = [[json.dumps(cell, ensure_ascii=False) if mark in cell else cell for cell in row] for row in [names, *rows]]
        text = json.dumps([dict(zip(names, row, strict=True)) for row in rows]) if rel.endswith("json") else "\n".join(map(mark.join, quoted)) + "\n"
        file = self.side.root / rel
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        if rng.random() < 0.3:
            card = f"{rel}.md"
            await self.work("card", lambda: vault.batch_atomic_write(
                [vault.PlannedWrite(path=self.side.root / card, content=page(None, "A card", type="dataset"))], vault_root=self.side.root))
        self.tables.append(rel)

    async def change(self) -> None:
        for _ in range(self.rng.randint(1, 3)):
            await self.rng.choice((lambda: self.save(1), lambda: self.save(4), self.correct, self.remove, self.table))()

    def call(self) -> tuple[str, dict]:
        rng, base = self.rng, self.side.base
        op = rng.choice(("connect", "connect", "connect", "address", "browse", "dataset"))
        if op == "address":
            url = rng.choice(self.urls)
            args = {"url": rng.choice((url, url, f" {url}#low", url.replace("https", "HTTPS")))}
            return op, args if rng.random() < 0.6 else {**args, "sha256": rng.choice(self.hashes)}
        if op == "browse":
            path = rng.choice(("", base.rstrip("/"), self.side.notes, f"{base}Entities", f"{base}Sources/Harbour Session", f"{base}Evidence"))
            if rng.random() < 0.5:
                return op, {"path": path, "max_depth": rng.choice((0, 1, 5)), "samples": rng.choice((0, 2, 9))}
            return op, {"path": path, "mode": "list", "recursive": rng.random() < 0.6, "limit": rng.choice((1, 3, 200)), "include_hidden": rng.random() < 0.3}
        if op == "dataset":
            args: dict = {"path": rng.choice(self.tables or [f"{base}Evidence/none.csv"])}
            column = rng.choice(("tool", "shelf", "date", "a b", "潮"))
            if rng.random() < 0.5:
                args["filters"] = [{"column": column, "op": rng.choice(("eq", "ne", "gt", "lte", "contains", "exists")), "value": rng.choice(VALUES)}]
            if rng.random() < 0.4:
                args["aggregate"] = rng.choice(("count", "profile", *(f"{name}:{column}" for name in ("sum", "min", "latest", "distinct", "group"))))
            else:
                args |= {"sort_by": column, "descending": rng.random() < 0.5, "limit": rng.choice((1, 7, 1000)), "offset": rng.choice((0, 2))}
            return op, args
        kind = rng.choice(("inbound-links", "inbound-links", "resolve-entity", "resolve-relation"))
        args = {"operation": kind, "limit": rng.choice((1, 2, 16))}
        path = rng.choice([*self.pages, f"{self.folder()}/{self.title()}.md"])
        if kind == "inbound-links":
            return op, {**args, "target": rng.choice((path, path.removesuffix(".md"), path.rpartition("/")[2].removesuffix(".md"), self.title()))}
        if kind == "resolve-entity":
            return op, {**args, "name": rng.choice((self.title(), self.title().upper()))}
        return op, {**args, "requested_relation": rng.choice(LABELS), **({"query": self.title()} if rng.random() < 0.4 else {})}


def shown(op: str, args: dict, oracle: dict, held: dict[str, int]) -> set[str]:
    """The pages and files that a reply shows, each of which the door must learn of. `held` are the pages of the store. What a
    relation only counts has its own test above."""
    if op == "dataset":
        return {args["path"]}
    if op == "address":
        return {row["path"] for row in [*oracle["sources"], oracle.get("same_bytes") or {}] if "path" in row}
    if op == "connect":
        rows = [*oracle.get("inbound", ()), *oracle.get("candidates", ()), *(oracle.get("derived_mentions") or {}).get("mentions", ())]
        rows += [place for row in oracle.get("unregistered_pressure", ()) for place in row["examples"]]
        target = oracle.get("target", "")
        return {row["path"] for row in rows if "path" in row} | ({target, f"{target}.md"} & set(held))
    if args.get("mode") == "list":
        return {row["path"] for row in oracle["entries"] if row["type"] == "file"}
    within = f"{args['path']}/" if args["path"] else ""
    found = {row["path"] for row in [*oracle["largest"], *oracle["oldest_unmodified"]]} | {*oracle["junk"]["zero_byte"], *oracle["junk"]["sync_conflicts"]}
    found |= {f"{row['path']}/{name}".removeprefix("/") for row in oracle["tree"] for name in row["sample_names"]}
    return {within + path for path in found}


async def compared(side: Side, op: str, args: dict) -> tuple[str, str]:  # noqa: F811
    """What the engine did, and how that differs from what Python does."""
    kind = args.get("operation") or args.get("mode") or op
    for _attempt in range(12):
        try:
            before = await told(side, op, args)
        except Exception as error:  # noqa: BLE001 - what Python words as an error the engine must not serve
            before = {"error": f"{type(error).__name__}: {error}"}
        revisions, served = stored(side), await asked(side, op, args)
        if not served.served:
            assert served.status == "not_served", (args, served.status, served.reason)
            return f"{kind} refused: {served.reason}", ""
        try:
            oracle = await told(side, op, args)
        except Exception as error:  # noqa: BLE001 - as above
            oracle = {"error": f"{type(error).__name__}: {error}"}
        # The service writes files of its own between two answers, and only a vault at rest can be compared.
        # Python's listing says of a folder that is there `path does not exist` while files land in it, so it is asked again.
        landing = op == "browse" and "NOT_FOUND" in oracle.get("error", "") and (side.root / args["path"]).is_dir()
        if before == oracle and revisions == stored(side) and not landing:
            break
        await asyncio.sleep(0.1)
    else:
        return f"{kind} never at rest", f"twelve times no two equal answers of Python, the last one: {oracle}"
    if json.dumps(served.reply, ensure_ascii=False) != json.dumps(oracle, ensure_ascii=False):
        return f"{kind} served", f"Python {json.dumps(oracle, ensure_ascii=False)}\nengine {json.dumps(served.reply, ensure_ascii=False)}"
    records = {record["path"]: record["revision"] for record in served.records}
    if lacking := shown(op, args, oracle, revisions) - set(records):
        return f"{kind} served", f"no record of {sorted(lacking)}"
    if kind == "resolve-entity" and len(records) != len(oracle["candidates"]) + oracle["omitted_candidate_count"]:
        return f"{kind} served", "not one record for each entity that the name finds"
    if op == "address" and len(records) < oracle["count"]:
        return f"{kind} served", "fewer records than counted Sources"
    if wrong := {path for path, revision in records.items() if path in revisions and revisions[path] != revision}:
        return f"{kind} served", f"records of another revision: {sorted(wrong)}"
    return f"{kind} served", ""


def test_a_vault_that_changes_reads_the_same_on_both_sides(side):  # noqa: F811
    """Whatever was just saved, corrected, moved or removed, both sides tell the same, and the door learns of each page."""
    harbour = Harbour(side, random.Random(f"{SEED} {side.nested}"))
    found: list[str] = []

    async def scenario():
        await harbour.save(16)
        await harbour.table()
        until = time.monotonic() + SECONDS
        while time.monotonic() < until and not found:
            if harbour.rng.random() < 0.8:
                await side.settled()
            for _ in range(12):
                op, args = harbour.call()
                outcome, difference = await compared(side, op, args)
                harbour.tally[outcome] += 1
                if difference:
                    found.append(f"{op} {args}\n{difference}")
            await harbour.change()
        side.served = sum(count for outcome, count in harbour.tally.items() if outcome.endswith(" served"))

    run(side, scenario)
    if report := os.environ.get("REVIEW_RR1_REPORT"):
        Path(f"{report}-{'nested' if side.nested else 'root'}-{SEED}.json").write_text(
            json.dumps({"tally": dict(harbour.tally.most_common()), "found": found, "pages": harbour.pages}, ensure_ascii=False, indent=1), encoding="utf-8")
    assert not found, found[0]
    lacking = {"inbound-links", "resolve-entity", "resolve-relation", "address", "browse", "list", "dataset"} - {
        outcome.removesuffix(" served") for outcome in harbour.tally if outcome.endswith(" served")}
    assert side.served > 30 and not lacking, (lacking, harbour.tally)
