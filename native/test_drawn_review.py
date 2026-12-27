"""Prove the drawers of the review modes on invented vaults: the engine answers what they draw, as Python does.

The frame here is built from the table alone (``drawn_reviews.KINDS``), so an entry that names a wrong part fails. Python writes
when it first shows an item, so for each request it answers once before the two sides are compared.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import itertools
import json
import os
import random
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
import test_review_parity as reviews  # noqa: E402
import test_upkeep_parity as listing  # noqa: E402
from read_conformance import drawn_review_queue, drawn_reviews  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_review_queue_parity import days_ago, page, source  # noqa: E402
from test_search_parity import serving  # noqa: E402

from evermatter import (  # noqa: E402
    commands,
    dreamer,
    dreamer_families,
    dreamer_store,
    init,
    read_engine_client,
    read_engine_queue_state,
    review_state,
    upkeep,
)
from evermatter.activation import ACTIVATION_CATEGORIES  # noqa: E402
from evermatter.collection_store import connection  # noqa: E402

pytestmark = pytest.mark.timeout(400)

for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

QUEUE, UPKEEP = "review_queue", "review_upkeep"
# With these seeds the drawn requests ask each mode for each state.
SEED, COUNT = 9, 30
QUEUED = 17246, 50


class Side(listing.Side):
    """One vault, asked as an entry of the table says."""

    kind: drawn_reviews.Kind

    def python(self, args: dict) -> str:
        dreamer_store.clear_reader_memo()
        return json.dumps(getattr(commands, self.kind.function)(self.root, **args), ensure_ascii=False)

    def frame(self) -> dict:
        frame = owner_frame(self.root)
        for part, (module, function) in self.kind.state.items():
            frame["state"][part] = getattr(importlib.import_module(module), function)(self.root)
        if (members := frame["state"].get("upkeep")) and self.sidecar.exists():
            assert self.sidecar.name == members["sidecar"]["file"]
            frame["store"]["files"][self.sidecar.name] = read_engine_client.file_identity(self.sidecar)
        return frame

    def ask(self, args: dict) -> read_engine_client.EngineReply:
        return self.engine.request(self.kind.operation, args, **self.frame())

    def decisions(self) -> bytes | None:
        path = review_state.state_path(self.root)
        return path.read_bytes() if path.exists() else None

    def requests(self, seed: int = SEED, count: int = COUNT) -> list[dict]:
        return first(self.kind, seed, count, self.root, connection.store_path(self.root))

    def compared(self, args: dict) -> tuple[dict, dict]:
        """The reply that Python gives before the comparison, and the one that both sides give then."""
        before = self.python(args)
        held = self.decisions()
        oracle = self.python(args)
        assert self.python(args) == oracle, "two calls of Python give the same bytes"
        served = self.ask(args)
        assert (served.status, served.reason) == ("served", None), args
        assert json.dumps(served.reply, ensure_ascii=False) == oracle, args
        assert self.decisions() == held, "nothing is written after the first call"
        self.told["served"] += 1
        return json.loads(before), json.loads(oracle)


@pytest.fixture(params=list(reviews.LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    engine_client = read_engine_client.ReadEngineClient(engine[1], **reviews.PATIENT)
    engine_client.reopen_store(1)
    dreamer.reset_for_tests()
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, reviews.LAYOUTS[request.param])
    dreamer.reset_for_tests()
    dreamer_store.clear_reader_memo()


def first(kind: drawn_reviews.Kind, seed: int, count: int, vault: Path, store: Path) -> list[dict]:
    return list(itertools.islice(kind.draw(random.Random(seed), vault, store), count))


def spelled(args: dict) -> str:
    """One text for all requests that ask the same: the order of the categories changes no reply."""
    return json.dumps({**args, "categories": sorted(args.get("categories", []))}, sort_keys=True)


# --- What is drawn ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", [QUEUE, UPKEEP])
def test_a_seed_gives_the_same_requests_and_enough_of_them(name, tmp_path):
    kind = drawn_reviews.KINDS[name]
    store = tmp_path / "Plum shelf.sqlite"

    def filled(pages: int) -> None:
        with closing(sqlite3.connect(store)) as link, link:
            link.execute("CREATE TABLE IF NOT EXISTS store_pages (path TEXT)")
            link.execute("DELETE FROM store_pages")
            link.executemany("INSERT INTO store_pages VALUES (?)", [(f"Shelf/Quince {at}.md",) for at in range(pages)])

    filled(3)
    held = hashlib.sha256(store.read_bytes()).digest()
    many = first(kind, 7, 6000, tmp_path / "vault", store)
    assert many == first(kind, 7, 6000, tmp_path / "vault", store) != first(kind, 8, 6000, tmp_path / "vault", store)
    assert len({spelled(args) for args in many}) >= 1000
    assert not any(word in json.dumps(many) for word in ("Plum", "Quince", str(tmp_path)))
    assert hashlib.sha256(store.read_bytes()).digest() == held and [path.name for path in tmp_path.iterdir()] == [store.name]

    limits = {args.get("limit") for args in many}
    highest = 128 if name == QUEUE else upkeep.MAX_REVIEW_LIMIT
    assert {None, 1, highest} <= limits and max(filter(None, limits)) == highest and min(filter(None, limits)) == 1
    views = review_state.VALID_VIEWS if name == QUEUE else upkeep._REVIEW_STATES
    for mode in drawn_review_queue.MODES if name == QUEUE else ("upkeep",):
        asked = [args for args in many if args["mode"] == mode]
        assert {args.get("state") for args in asked} == {None, *views}, mode
        known = {"upkeep": upkeep.FAMILY_ORDER, "activation": ACTIVATION_CATEGORIES}.get(mode, ())
        assert {category for args in asked for category in args.get("categories", ())} == set(known), mode
        assert {len(args.get("categories", ())) for args in asked} == set(range(len(known) + 1)), mode

    # The store is closed again as soon as the first request is there, and a larger one allows higher limits.
    filled(300)
    requests = kind.draw(random.Random(7), tmp_path / "vault", store)
    next(requests)
    if Path("/proc/self/fd").is_dir():
        opened = {os.readlink(link) for link in Path("/proc/self/fd").iterdir() if link.is_symlink()}
        assert str(store) not in opened
    top = max(args.get("limit", 0) for args in itertools.islice(requests, 6000))
    assert top > 300 if name == QUEUE else top == highest


# --- The two sides ---------------------------------------------------------------------------


def shelf() -> dict[str, str]:
    """Something for each mode to find: Sources that wait, old conclusions, and pages that link nothing or too little."""
    old = lambda title, days, body="It cools slowly.\n": page(title, body, updated=days_ago(days))  # noqa: E731
    return {
        **{f"Sources/Notes/{name} notes.md": source(f"{name} notes", captured=days_ago(days))
           for name, days in (("Quince", 200), ("Medlar", 120), ("Damson", 91), ("Sorrel", 45), ("Fennel", 31), ("Lovage", 12), ("Borage", 2))},
        **{f"Shelf/{name}.md": old(name, days) for name, days in (
            ("Bradawl", 900), ("Spokeshave", 800), ("Gimlet", 731), ("Froe", 640), ("Adze", 500), ("Burnisher", 400))},
        "Shelf/Harbour walk.md": page("Harbour walk", "Past the [[Shelf/Adze]] shop.\n"),
        "Shelf/Orchard.md": page("Orchard", "## Relations\n\n- supports [[Shelf/Harbour walk]]\n"),
        "Shelf/Old mill.md": page("Old mill", "## Relations\n\n- zigzags_to [[Shelf/Orchard]]\n"),
        "Shelf/Oak table.md": page("Oak table", "## Claim\n\nOak lasts.\n"),
        **{f"Shelf/{name}.md": page(name, "## Relations\n\n- contradicts [[Shelf/Whetstone]]\n") for name in ("Awl", "Brace", "Chisel", "Drill")},
        "Shelf/Whetstone.md": page("Whetstone", "See [[Shelf/Adze]].\n"),
    }


def decide(side: Side) -> None:
    """For each mode one item in each state, and in one family enough dismissals for the offer to quiet it."""
    ledger = review_state.ReviewStateStore(side.root)
    actions = [{"action": "snooze", "until": "2999-01-01"}, {"action": "competing"}, *[{"action": "dismiss"}] * review_state.QUIET_OFFER_DISMISSALS]
    for args, count in (({"mode": "unprocessed-sources"}, 5), ({"mode": "stale"}, 3), ({"mode": "activation"}, 3),
                        ({"mode": "relation-debt"}, 3), ({"mode": "contradiction"}, 3)):
        items = json.loads(side.python(args))["items"]
        for item, decision in zip(items, actions[:count], strict=False):
            ledger.apply(item["item_id"], item["fingerprint"], family=item["categories"][0], **decision)


def test_the_drawn_queue_requests_are_answered_as_python_answers_them(side):
    side.kind = drawn_reviews.KINDS[QUEUE]

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write(shelf())
            requests = side.requests(*QUEUED)
            assert requests == side.requests(*QUEUED)
            # Before Python showed an item, the engine leaves each request that shows one to Python.
            early = Counter()
            for args in requests:
                served = await asyncio.to_thread(side.ask, args)
                early[served.reason or served.status] += 1
            assert side.decisions() is None, "the engine writes nothing"
            await asyncio.to_thread(decide, side)
            seen, offered = {}, 0
            for args in requests:
                before, reply = await asyncio.to_thread(side.compared, args)
                offered += len(before.get("quiet_offers", ()))
                assert "quiet_offers" not in reply
                for item in reply["items"]:
                    assert item["first_surfaced_at"]
                    seen.setdefault(args["mode"], Counter())[item["state"]] += 1
                seen.setdefault("cut", Counter())[reply["truncated"] > 0] += 1
            return early, seen, offered

    early, seen, offered = asyncio.run(scenario())
    assert set(early) == {"upkeep_due", "served"} and early["upkeep_due"] > 5, early
    assert offered == 1, "the offer is made once"
    assert all(set(seen[mode]) == set(review_state.VALID_STATES) for mode in drawn_review_queue.MODES), seen
    assert set(seen["cut"]) == {True, False}, seen
    assert side.told == {"served": QUEUED[1]}


def test_the_drawn_upkeep_requests_are_answered_as_python_answers_them(side):
    side.kind = drawn_reviews.KINDS[UPKEEP]

    async def scenario():
        async with serving():
            await listing.filled(side)
            requests = side.requests()
            assert requests == side.requests()
            items = {item["family"]: item for item in json.loads(side.python({"mode": "upkeep"}))["items"]}
            for family, asked in {"upkeep_link": {"action": "dismiss", "why": "false_positive: apart"},
                                  "upkeep_fold": {"action": "snooze", "until": "2999-01-01"}}.items():
                await listing.decided(side, ref=items[family]["context_route"]["args"]["ref"], expected_fingerprint=None, **asked)
            held = side.decisions()
            states, families, cut = Counter(), set(), set()
            for args in requests:
                before, reply = await asyncio.to_thread(side.compared, args)
                assert before == reply and reply["status"] == "available", "no call changes the next one"
                states.update(item["disposition"]["state"] for item in reply["items"])
                families |= {item["family"] for item in reply["items"]}
                cut.add(reply["truncated"])
            assert side.decisions() == held, "Python writes nothing"
            return states, families, cut

    states, families, cut = asyncio.run(scenario())
    assert set(states) == {"open", "snoozed", "dismissed"}, states
    assert families == set(upkeep.FAMILY_ORDER) - {dreamer_families.DUPLICATE_FAMILY}
    assert cut == {True, False}
    assert side.told == {"served": COUNT}


# --- The refusals ----------------------------------------------------------------------------


def test_a_page_that_the_engine_cannot_read_refuses_the_modes_that_read_it(side):
    side.kind = drawn_reviews.KINDS[QUEUE]
    # The audit behind two of the lists takes no page that names a registry of its own, and nor does an activation.
    reading = {"activation", *read_engine_queue_state.AUDITED}

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({**shelf(), "Shelf/Pear crate.md": page("Pear crate", "It is empty.\n", registry_scope="quay")})
            told = Counter()
            for args in side.requests(*QUEUED):
                await asyncio.to_thread(side.python, args)
                served = await asyncio.to_thread(side.ask, args)
                told[args["mode"] in reading, served.reason or served.status] += 1
            return told

    told = asyncio.run(scenario())
    assert set(told) == {(True, "page_unported"), (False, "served")} and told.total() == QUEUED[1], told


def test_a_list_without_its_sidecar_is_refused_and_a_duplicate_that_nothing_supports_is_not_shown(side):
    side.kind = drawn_reviews.KINDS[UPKEEP]
    duplicate = dreamer_families.DUPLICATE_FAMILY

    async def scenario():
        async with serving():
            await side.write({"Shelf/Bradawl.md": page("Bradawl", "It is short.\n")})
            for args in side.requests():
                await side.refused(args, "index_missing")
            await listing.filled(side)
            # No row cites the page, so the fact is gone. `test_upkeep_parity` has the duplicates that hold.
            row = listing.rows_of(side)["upkeep_fold"]
            listing.changed(side, row["id"], family=duplicate, kind=dreamer_families.DUPLICATE_KIND)
            for args in side.requests():
                _, reply = await asyncio.to_thread(side.compared, args)
                assert duplicate not in {item["family"] for item in reply["items"]}

    asyncio.run(scenario())
    assert side.told == {"index_missing": COUNT, "served": COUNT}
