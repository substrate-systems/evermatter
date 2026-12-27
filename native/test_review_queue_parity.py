"""Compare the engine's reviews that rank findings with Python's: `unprocessed-sources`, `stale` and
`activation`.

Python is the oracle: ``commands.op_review_memory`` on the same vault. A reply must be the same text, with the keys in
Python's order at every depth. Python writes when it first shows an item, so each comparison lets it answer first; a test
of its own holds what the engine does before that.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import random
import subprocess
import threading
import time
import unicodedata
from pathlib import Path

import pytest
import test_read_page_parity as reads
import test_review_parity as reviews
from test_read_page_parity import (
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_search_parity import serving

from evermatter import (
    access,
    audit,
    contradiction_stance,
    init,
    read_engine_audit_state,
    read_engine_client,
    read_engine_queue_state,
    review_pass,
    review_state,
    source_corrections,
)
from evermatter.governance import policy
from evermatter.vault_store import derivation

pytestmark = pytest.mark.timeout(400)

# The shared fixtures of `tests/`, as `test_review_parity` holds them.
for _name, _held in vars(reviews.conftest).items():
    if isinstance(_held, type(reviews.conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

BACKLOG, STALE, ACTIVATION = {"mode": "unprocessed-sources"}, {"mode": "stale"}, {"mode": "activation"}
UNLINKED, PAIRS = {"mode": "relation-debt"}, {"mode": "contradiction"}
DEBT = {**ACTIVATION, "categories": ["relation_debt"]}
STATES = ("open", "all", "snoozed", "dismissed", "competing")
IDS = [f"0f8fad5b-d9cb-469f-a165-7086772895{at:02x}" for at in range(64)]


def sent(root: Path, mode: str) -> dict:
    """The parts of the frame that such a review reads beside those of each review."""
    parts = {"queue": read_engine_queue_state.queue_frame_state(root, mode)}
    if named := read_engine_queue_state.AUDITED.get(mode):
        parts["audit"] = read_engine_audit_state.audit_frame_state(root, named, read_engine_queue_state.queue_day())
    return parts


class Side(reviews.Side):
    """The two answers to a review of findings, with the part of the frame that such a review reads."""

    def ask(self, args: dict, **frame) -> read_engine_client.EngineReply:
        def queued(state: dict) -> dict:
            return change({**state, **sent(self.root, args["mode"])})
        change = frame.pop("state", lambda state: state)
        return super().ask(args, state=queued, **frame)

    @property
    def ledger(self) -> review_state.ReviewStateStore:
        return review_state.ReviewStateStore(self.root)

    def held(self) -> bytes | None:
        return self.ledger.path.read_bytes() if self.ledger.path.exists() else None

    async def items(self, args: dict, **more) -> list[dict]:
        return (await self.same({**args, "limit": 0, **more}))["items"]


@pytest.fixture(params=list(reviews.LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, reviews.LAYOUTS[request.param])


page = reviews.page


def source(title: str, body: str = "# Note\n\nThe kiln cools slowly.\n", **front) -> str:
    return page(title, body, **{"type": "source", "source_type": "article", **front})


def raw(header: str, body: str = "text\n") -> str:
    return f"---\n{header}\n---\n\n{body}"


def days_ago(count: int) -> str:
    return (dt.datetime.now(dt.UTC).date() - dt.timedelta(days=count)).isoformat()


# --- Unprocessed Sources ---------------------------------------------------------------------


def shelf_of_sources() -> dict[str, str | bytes]:
    """Sources in each state of coverage, and headers that a YAML writer spells in each of its styles."""
    cites = lambda *names, **front: page("x", "text", **{"type": "insight", "sources": [f"[[{name}]]" for name in names], **front})  # noqa: E731
    at = "Sources/Notes/"
    return {
        f"{at}Zinc kiln.md": source("Zinc kiln", captured=days_ago(95)),
        f"{at}Ash glaze.md": source("Ash glaze", captured=days_ago(95), domain="craft"),
        f"{at}Moss bed.md": source("Moss bed", captured=days_ago(29)),
        f"{at}Fern bed.md": source("Fern bed", captured=days_ago(30), import_collection="Garden", collection_path="Garden/beds/fern.md"),
        f"{at}No day.md": source("No day"),
        f"{at}Odd day.md": source("Odd day", captured="last spring", created=days_ago(3)),
        f"{at}Tomorrow.md": source("Tomorrow", captured=days_ago(-2)),
        f"{at}Created.md": source("Created", captured="", created=f"{days_ago(5)}T23:30:00-05:00"),
        # Compiled by a live page that cites it back, by one that does not, by none that lives, and by none at all.
        f"{at}Done.md": source("Done", captured=days_ago(9), ingested_into=["[[Shelf/Cites done]]"]),
        "Shelf/Cites done.md": cites("Sources/Notes/Done"),
        f"{at}Unclaimed.md": source("Unclaimed", captured=days_ago(9), ingested_into="[[Shelf/Cites done]]"),
        f"{at}Lost.md": source("Lost", captured=days_ago(8), ingested_into=[
            "[[Shelf/No such page]]", ["[[Shelf/Replaced]]", "[[Shelf/Draft|the draft]]"], "[[Shelf/Draft|the draft]]", "", 7,
            "https://example.org/a", "[[Shelf/Dropped#End]]", "Shelf/" + "long name " * 20]),
        "Shelf/Replaced.md": cites("Sources/Notes/Lost", status="superseded"),
        "Shelf/Draft.md": cites("Sources/Notes/Lost", status="draft"),
        "Shelf/Dropped.md": cites("Sources/Notes/Lost", status="Archived"),
        f"{at}By id.md": source("By id", captured=days_ago(7), exomem_id=IDS[1], ingested_into=[f"exomem://memory/{IDS[2]}"]),
        "Shelf/Holds id.md": page("Holds id", "text", type="insight", exomem_id=IDS[2], sources=f"evermatter://memory/{IDS[1]}"),
        f"{at}No id.md": source("No id", captured=days_ago(7), exomem_id=IDS[3], ingested_into=[f"evermatter://memory/{IDS[4]}"]),
        # A correction carries the citation of the Source that it corrects.
        f"{at}Corrected.md": source("Corrected", captured=days_ago(6), supersedes="[[Sources/Notes/Wrong]]", ingested_into=["[[Shelf/Cites wrong]]"]),
        f"{at}Wrong.md": source("Wrong", captured=days_ago(6), status="superseded"),
        "Shelf/Cites wrong.md": cites("Sources/Notes/Wrong"),
        f"{at}Recap.md": source("Recap", source_type="episode", captured=days_ago(400)),
        f"{at}Custody.md": source("Custody", custody_only=True, captured=days_ago(400)),
        f"{at}Header only.md": f"---\ntype: source\ncaptured: {days_ago(12)}\n---\n",
        f"{at}No line end.md": raw(f"type: source\ncaptured: {days_ago(13)}", "ends here"),
        f"{at}Windows.md": raw(f"type: source\ncaptured: {days_ago(13)}\nauthor: a\u00a0b", "one\ntwo\n").replace("\n", "\r\n"),
        f"{at}Empty.md": "", "Shelf/Empty.md": "", "Shelf/Bare.md": "no header",
        f"{at}Values.md": raw("\n".join((
            "type: source", f"captured: {days_ago(14)}", "z: [1, 2.50, 1.0e+20, true, null, 'yes', \"no\", '12', '1.5', '2026-01-01']", "a: {y: [], x: {}, w: [[1, 2], [3]], v: [{k: 1, j: 2}]}",
            "moment: 2026-08-05T09:12:33Z", "local: 2026-08-05 09:12:33.5+02:00", "colon: 'a: b'", "hash: 'a #b'", "quote: \"it's\"", "dash: '- a'",
            "lead: ' a'", "trail: 'a '", "star: '*a'", "at: '@a'", "tab: \"a\\tb\"", "lines: \"one\\n two\\n\\n three \"", "bell: \"a \\a b\"",
            "wide: \"\\u4e16 \\u754c\"", "shell: \"\\U0001F41A x\"", "empty: ''", "tilde: '~'", "eq: '='", "merge: '<<'", "doc: '--- a'", "ends: 'a:'",
            "long: " + "a word that goes on " * 9, "longer: '" + "it''s a word " * 12 + "'", "tabbed: \"" + "x\\ty " * 40 + "\"", "ends_wide: '" + "b" * 100 + " c'",
        ))),
        "log.md": "# Log\n",
    }


def test_the_backlog_is_the_same_text(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            assert (await side.same(BACKLOG))["total"] == 0
            await side.write({"Sources/Notes/Zinc kiln.md": source("Zinc kiln", captured=days_ago(95))})
            only = await side.same(BACKLOG)
            assert [item["severity"] for item in only["items"]] == ["warn"]
            await side.write(shelf_of_sources())
            for limit in (None, 0, 1, 3, 25, 1000, -1):
                reply = await side.same({**BACKLOG, "limit": limit})
                assert (reply["note"] is None) == (reply["truncated"] == 0)
            for state in (*STATES, " Open ", "", None):
                await side.same({**BACKLOG, "state": state, "limit": 5})
            return await side.same({**BACKLOG, "limit": 0})

    reply = asyncio.run(scenario())
    names = [Path(item["path"]).stem for item in reply["items"]]
    assert names[:3] == ["Ash glaze", "Zinc kiln", "Fern bed"] and set(names[-2:]) == {"No day", "Odd day"}, names
    assert not {"Done", "By id", "Recap", "Custody", "Wrong", "Corrected"} & set(names), names
    details = {Path(item["path"]).stem: item["reasons"][0] for item in reply["items"]}
    assert "missing, pending, retired" in details["Lost"]["detail"] and details["Lost"]["meta"]["derivative_count"] > 5
    assert details["Unclaimed"]["meta"]["derivatives"][0]["reason"] == "claim_unresolved"
    assert side.told["served"] == 18


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_generated_headers_have_the_same_version(side):
    """The version of a signal is a hash over PyYAML's own text of the header, so each character of it counts."""
    rng = random.Random(24)
    pieces = ("a", "word", "é", "世", "'", '"', ":", ": ", " #", "#", "-", "- ", "?", "? ", ",", "[", "]", "{", "}", "&", "*", "!", "|", ">", "%", "@", "`", "~", "=", "<<",
              " ", "  ", "\n", "\n\n", " \n", "\n ", "\t", "\u0085", "\u2028", "\u00a0", "\ufeff", "\U0001f41a", "\\", "0", "1", ".", "e", "_", "12:30", "yes", "null",
              "---", "...", "long words that go on ", "x" * 70)

    def text() -> str:
        return "".join(rng.choices(pieces, k=rng.choice((1, 1, 2, 3, 5, 9, 20))))

    def value(depth: int = 0):
        kind = rng.randrange(9 if depth < 3 else 6)
        if kind == 6:
            return [value(depth + 1) for _ in range(rng.randrange(4))]
        if kind >= 7:
            return {f"k{at}": value(depth + 1) for at in range(rng.randrange(4))}
        return rng.choice((0.1, 1e16, -2.5, 3, None, True)) if kind == 0 else text()

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            pages = {}
            for at in range(30):
                front = {f"f{field}": value() for field in range(rng.choice((1, 2, 4)))}
                pages[f"Sources/Notes/Slip {at}.md"] = page(f"Slip {at}", "x", type="source", source_type="article", captured=days_ago(at), **front)
            # One header that the port does not read hands back the whole review, so each page stands alone in it.
            for text_of in pages.values():
                await side.write({"Sources/Notes/Slip.md": text_of})
                await side.same(BACKLOG, refusals=("page_unported",))

    asyncio.run(scenario())
    assert side.told["served"] > 9, side.told


# --- Decisions -------------------------------------------------------------------------------


@pytest.mark.parametrize("asked", [BACKLOG, STALE, DEBT, UNLINKED, PAIRS], ids=["backlog", "stale", "activation", "unlinked", "pairs"])
def test_each_decision_and_disposition_changes_the_queue_alike(side, asked):
    family = {"unprocessed-sources": "unprocessed_source", "stale": "stale_review", "contradiction": "corpus_contradictions"}.get(asked["mode"], "relation_debt")
    make = source if asked is BACKLOG else page
    folder = "Sources/Notes/" if asked is BACKLOG else "Shelf/"

    def written(body: str = "The kiln cools.\n") -> dict[str, str]:
        body += "\n## Relations\n\n- contradicts [[Shelf/Whetstone]]\n" if asked is PAIRS else ""
        return {f"{folder}Slip {at}.md": make(f"Slip {at}", body, updated=days_ago(900 - at % 3), captured=days_ago(40 - at % 3)) for at in range(8)}

    async def every(**more) -> dict[str, dict]:
        return {state: await side.same({**asked, "state": state, "limit": 3, **more}) for state in STATES}

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write(written() | ({"Shelf/Whetstone.md": page("Whetstone", "x")} if asked is PAIRS else {}))
            items = await side.items(asked)
            assert len(items) == (9 if asked in (DEBT, UNLINKED) else 8)
            more = len(items) - 8
            today = dt.datetime.now(dt.UTC).date()
            chosen = ({"action": "dismiss", "why": "handled: kept as it is"}, {"action": "competing"}, {"action": "snooze", "until": today.isoformat(), "why": "later"},
                      {"action": "snooze", "until": (today - dt.timedelta(days=1)).isoformat()}, {"action": "dismiss"})
            for item, decision in zip(items, chosen, strict=False):
                side.ledger.apply(item["item_id"], item["fingerprint"], family=family, **decision)
            replies = await every()
            assert replies["all"]["state_summary"] == {"open": 4 + more, "snoozed": 1, "dismissed": 2, "competing": 1}
            assert any("state_detail" in item for item in await side.items(asked)), "a lapsed snooze is told"
            # A decision holds for the version that it was made on.
            await side.write({name: text for name, text in written("The kiln cooled.\n").items() if name.endswith(("0.md", "1.md", "2.md"))})
            assert (await every())["all"]["state_summary"]["open"] > 4 + more

            for disposition in ("quiet", "off", "normal"):
                side.ledger.set_disposition(family, disposition, why="deferred: not now")
                replies = await every()
                assert bool(replies["open"]["total"]) == (disposition != "off")
                assert ("disposition" in replies["all"]["items"][0]) == (disposition != "normal")

    asyncio.run(scenario())
    assert side.told["served"] == 27


def test_a_write_that_a_review_owes_stays_with_python(side):
    """Python stamps an item when it first shows it, and offers once to quiet a family. The served call leaves the bytes
    of the file as Python's own second call leaves them."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({f"Sources/Notes/Slip {at}.md": source(f"Slip {at}", captured=days_ago(40 - at)) for at in range(6)})
            before = side.held()
            await side.refused(BACKLOG, "upkeep_due")
            assert side.held() == before, "the engine writes nothing"
            await asyncio.to_thread(side.python, {**BACKLOG, "limit": 2})
            stamped = side.held()
            assert stamped != before
            # What is not shown has no stamp, and needs none until it is shown.
            await side.same({**BACKLOG, "limit": 2})
            assert side.held() == stamped, "Python's second call and the engine's leave the file alone"
            await side.refused({**BACKLOG, "limit": 3}, "upkeep_due")
            items = await side.items(BACKLOG)

            # A stamp under another family is one that Python writes again.
            payload = json.loads(side.held())
            row = payload["surfaced"][f"{items[0]['item_id']}:{items[0]['fingerprint']}"]
            row["family"] = "relation_debt"
            side.ledger.path.write_text(json.dumps(payload))
            await side.refused(BACKLOG, "upkeep_due")
            await side.same(BACKLOG)

            for item in items[:3]:
                side.ledger.apply(item["item_id"], item["fingerprint"], action="dismiss", family="unprocessed_source")
            await side.refused(BACKLOG, "upkeep_due")
            offered = json.loads(await asyncio.to_thread(side.python, BACKLOG))
            assert offered["quiet_offers"], offered
            after = side.held()
            assert "quiet_offers" not in await side.same(BACKLOG)
            assert side.held() == after

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_a_state_file_that_python_would_refuse_or_change_stays_with_python(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Sources/Notes/Slip.md": source("Slip", captured=days_ago(40))})
            await side.same(BACKLOG)
            whole = json.loads(side.held())
            for bad in (b"{", b"[]", b"\xff", json.dumps({**whole, "version": 3}).encode(), json.dumps({**whole, "version": 5}).encode(),
                        json.dumps({**whole, "records": []}).encode(), json.dumps({**whole, "vocabulary": {}}).encode()):
                side.ledger.path.write_bytes(bad)
                await side.refused(BACKLOG, "page_unported")
            side.ledger.path.write_text(json.dumps({**whole, "dispositions": None, "stats": []}))
            await side.same(BACKLOG)

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_each_mode_counts_days_by_its_own_clock(side, monkeypatch):
    """`attention` takes the day in UTC, and `activation` leaves it to the local clock."""
    utc = dt.datetime.now(dt.UTC)
    # At any hour one of these two zones has another day than UTC.
    monkeypatch.setenv("TZ", "Etc/GMT-14" if utc.hour >= 11 else "Etc/GMT+12")
    time.tzset()
    try:
        local, today = dt.date.today(), dt.datetime.now(dt.UTC).date()
        assert local != today

        async def scenario():
            async with serving() as client:
                await side.opened(client)
                await side.write({"Sources/Notes/Slip.md": source("Slip", captured=days_ago(40)), "Shelf/Slip.md": page("Slip", "x", updated=days_ago(400))})
                for asked, clock in ((BACKLOG, today), (STALE, today), (UNLINKED, today), (DEBT, local)):
                    items = await side.items(asked)
                    for item in items:
                        side.ledger.apply(item["item_id"], item["fingerprint"], action="snooze", until=min(local, today).isoformat())
                    snoozed = (await side.same({**asked, "state": "all"}))["state_summary"]["snoozed"]
                    assert snoozed == (len(items) if clock == min(local, today) else 0), asked

        asyncio.run(scenario())
    finally:
        monkeypatch.undo()
        time.tzset()
    assert side.told["served"] == 8


def test_a_reply_names_each_page_that_it_counts(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Zinc.md": page("Zinc", "x", updated=days_ago(400)), "Shelf/Links.md": page("Links", "[[Shelf/Zinc]]", sources="[[Sources/Notes/Slip]]"),
                              "Shelf/Other.md": page("Other", "[[Shelf/Nowhere]]"), "Sources/Notes/Slip.md": source("Slip", ingested_into="[[Shelf/Other]]")})
            named = {}
            for asked in (BACKLOG, STALE, ACTIVATION, UNLINKED):
                await side.same(asked)
                records = (await asyncio.to_thread(side.ask, asked)).records
                named[asked["mode"]] = {Path(record["path"]).stem for record in records}
            return named

    assert asyncio.run(scenario()) == {
        "unprocessed-sources": {"Slip", "Other"}, "stale": {"Zinc", "Links"}, "activation": {"Anvil", "Zinc", "Links", "Other"},
        # The audit also names the registry by which it told a relation from a link.
        "relation-debt": {"Anvil", "Zinc", "relation-registry"}}


# --- Stale conclusions -----------------------------------------------------------------------


def shelf_of_conclusions() -> dict[str, str | bytes]:
    old = lambda title, body="text\n", **front: page(title, body, **{"updated": days_ago(400), **front})  # noqa: E731
    return {
        "Shelf/Zinc pot.md": old("Zinc pot"), "Shelf/Ash pot.md": old("Ash pot"),
        "Shelf/Older.md": old("Older", updated=days_ago(730)), "Shelf/Almost.md": old("Almost", updated=days_ago(729)),
        "Shelf/Young.md": old("Young", updated=days_ago(364)), "Shelf/Edge.md": old("Edge", updated=days_ago(365)),
        "Shelf/No day.md": old("No day", updated=""), "Shelf/Made.md": old("Made", updated="", created=days_ago(500)),
        "Shelf/Once.md": old("Once"), "Shelf/Twice.md": old("Twice"), "Shelf/Self.md": old("Self", "[[Shelf/Self]] and [[Shelf/Self|again]]"),
        "Shelf/Links.md": page("Links", "[[Shelf/Once]] [[shelf/ONCE.md]] [[ Shelf/Twice |x]] [[Shelf/Older#Top]] [[/Shelf/Edge.md]] [[]] [[|]] `[[Shelf/Made]]`\n[[Knowledge Base/Shelf/Edge]]\n",
                               related=["[[Shelf/Zinc pot]]", {"deep": "see [[Shelf/Ash pot]]"}]),
        "Shelf/More links.md": page("More links", "[[Shelf/Twice]]\n[[a [[Shelf/Older]]\n[[Shelf/\nOnce]]", up="[[Shelf/Ash pot]]"),
        "Shelf/Archived.md": old("Archived", status="archived"), "Shelf/Gone.md": old("Gone", status="superseded"),
        "Shelf/Dropped.md": old("Dropped", status="Abandoned"), "Shelf/Draft.md": old("Draft", status="draft"),
        "Shelf/Shelf-Architecture.md": old("Shelf architecture"), "Shelf/Tagged.md": old("Tagged", tags=["Hub"]), "Shelf/Tag text.md": old("Tag text", tags="hub"),
        "Shelf/index.md": old("Listing"),
        "Entities/index.md": page("Entities", "[[Shelf/Once]] [[Shelf/Self]]"), "Entities/Concepts/Lathe.md": old("Lathe", type="entity"),
        "Shelf/A.md.md": old("Twice named"), "Sources/Notes/Raw.md": source("Raw", updated=days_ago(900)),
        "Shelf/Cafe\u0301.md": old("Cafe\u0301"), "Shelf/To cafe.md": page("To cafe", "[[Shelf/Caf\u00e9]] [[Shelf/CAFE\u0301]]"),
        "Shelf/Untyped.md": f"---\nupdated: {days_ago(900)}\n---\nx", "Shelf/Empty.md": "",
    }


def test_the_stale_conclusions_are_the_same_text(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            assert (await side.same(STALE))["total"] == 0
            await side.write({"Shelf/Zinc pot.md": page("Zinc pot", "x", updated=days_ago(400))})
            assert (await side.same(STALE))["total"] == 1
            await side.write(shelf_of_conclusions())
            for limit in (None, 0, 1, 4, 1000):
                await side.same({**STALE, "limit": limit})
            for state in STATES:
                await side.same({**STALE, "state": state, "limit": 4})
            return await side.items(STALE)

    items = asyncio.run(scenario())
    found = {Path(item["path"]).stem: item["reasons"][0]["meta"] for item in items}
    assert {"Zinc pot", "Older", "Once", "Self", "Made", "Dropped", "Lathe", "Tag text"} <= set(found), found
    assert not {"Twice", "Young", "No day", "Gone", "Draft", "Shelf-Architecture", "Tagged", "Raw", "index", "Ash pot"} & set(found), found
    assert (found["Once"]["inbound_count"], found["Self"]["inbound_count"], found["Older"]["age_bucket"], found["Almost"]["age_bucket"]) == (1, 0, "stale", "aging")
    assert side.told["served"] == 13


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_the_logs_order_the_stale_conclusions(side, tmp_path, monkeypatch):
    """No log, a log without a hit and a log with hits are three replies."""
    logs = tmp_path / "relevance"
    logs.mkdir()
    monkeypatch.setattr(audit, "_RELEVANCE_LOGS_DIR", logs)
    rng = random.Random(8)

    def write(name: str, rows: list[dict]) -> None:
        (logs / name).write_text("".join(json.dumps(row) + "\n" for row in rows))

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            names = [f"Shelf/Slip {at}.md" for at in range(30)]
            await side.write({name: page(name, "x", updated=days_ago(400 + at % 4)) for at, name in enumerate(names)})
            plain = await side.items(STALE)
            monkeypatch.delenv("EVERMATTER_DISABLE_RELEVANCE_CHECK")
            assert await side.items(STALE) == plain, "no log is no signal"
            write("queries.jsonl", [{"ts": f"{days_ago(3)}T10:00:00", "top_k": []}])
            quiet = (await side.items(STALE))[0]["reasons"][0]
            assert quiet["meta"]["access_count"] == 0 and quiet["meta"]["access_observations"] is None, quiet
            hits = [{"ts": f"{days_ago(rng.randrange(1, 300))}T10:00:00", "top_k": [{"path": side.path(rng.choice(names))}]} for _ in range(24)]
            write("queries.jsonl", [*hits, {"ts": "never", "top_k": [{"path": side.path(names[0])}]}])
            write("reads.jsonl", [{"ts": f"{days_ago(at + 2)}T10:00:00", "read_path": side.path(names[at])} for at in range(12)])
            write("writes.jsonl", [{"ts": f"{days_ago(50)}T10:00:00", "cited_sources": [side.path(names[2]), names[3]]}])
            used = await side.items(STALE)
            meta = [item["reasons"][0]["meta"] for item in used]
            assert len(used) < 30 and any(row["activation"] for row in meta) and meta[0]["activation"] is None, meta
            for name, value in (("EVERMATTER_STALE_DECAY", "0.37"), ("EVERMATTER_STALE_AGE_DAYS", "402"), ("EVERMATTER_STALE_MAX_ACCESS", "0")):
                monkeypatch.setenv(name, value)
                await side.items(STALE)
            # A weight below zero has no logarithm: Python answers with its own error.
            monkeypatch.setenv("EVERMATTER_STALE_W_SURFACED", "-9")
            await side.refused(STALE, "upkeep_due")

    asyncio.run(scenario())
    assert side.told["served"] == 7


# --- Activation ------------------------------------------------------------------------------


def shelf_of_connections() -> dict[str, str]:
    """Pages that are connected in each way that the scan tells apart, in no alphabetical order."""
    note = lambda title, body="text\n", **front: page(title, body, **front)  # noqa: E731
    return {
        "Shelf/Zinc.md": note("Zinc"), "Shelf/Alone.md": note("Alone"),
        "Shelf/Linked.md": note("Linked", "See [[Shelf/Zinc]] and [[Shelf/Alone|it]].\n"),
        "Shelf/In code.md": note("In code", "`[[Shelf/Zinc]]`\n\n```\n[[Shelf/Zinc]]\n```\n\n``a [[b]]`` ` [[Shelf/Zinc]]\n"),
        "Shelf/Typed.md": note("Typed", "text\n\n## Relations\n\n- supports [[Shelf/Zinc]]\n- depends_on [[Shelf/Alone]]\n"),
        "Shelf/Legacy.md": note("Legacy", "- supports: [[Shelf/Zinc]]\n- see [[Shelf/Zinc]]\n- moors-to: [[Shelf/Alone]]\n- Moors-To: [[Shelf/Zinc]]\n"),
        "Shelf/Unknown.md": note("Unknown", "## Relations\n\n- zigzags_to [[Shelf/Zinc]]\n- moors_to [[Shelf/Zinc]]\n- Bad-Case [[Shelf/Zinc]]\n- no target\n- moors_to [[Shelf/Alone]]\n"),
        "Shelf/Claims.md": note("Claims", "## Decision\n\nUse oak.\n\n## Claim\n\nOak lasts.\n\n### Evidence\n\nA bench.\n"),
        "Shelf/Rests.md": note("Rests", "## Claim\n\nOak lasts.\n", sources=["[[Sources/Notes/Raw]]", "Shelf/Zinc"]),
        "Shelf/Unit.md": note("Unit", "## Claim\n- id: oak-lasts\n- relations: supports: [[Shelf/Zinc]], moors to: [[Shelf/Alone]], no colon, supports:\n\nOak lasts.\n\n"
                              "## Claim\n- relations: floats-by: [[Shelf/Alone]]\n\nElm does not.\n"),
        "Shelf/Observed.md": note("Observed", "## Observations\n- [finding] An anvil rings #iron\n- [moss] Green\n"),
        "Shelf/Category.md": note("Category", "## Question\n- category: finding\n\nWhich oak?\n"),
        "Shelf/Fields.md": note("Fields", related=["[[Shelf/Zinc]] [[Shelf/Alone|x]]", "plain", 3, None, {"k": "[[Shelf/Zinc]]"}], transcripts="", evidence="  "),
        "Shelf/Follows.md": note("Follows", supersedes="[[Shelf/Zinc]]", superseded_by=["[[Shelf/Alone]]"], evidence_paths=["Evidence/a.png"]),
        "Shelf/Draft.md": note("Draft", status="draft"), "Shelf/Dropped.md": note("Dropped", status="abandoned"), "Shelf/Live.md": note("Live", status="Active"),
        "Shelf/INDEX.md": note("Listing"), "Shelf/Old-Snapshot.md": note("Old snapshot"), "Shelf/Tagged.md": note("Tagged", tags=[" #Hub "]),
        "Shelf/Loose type.md": note("Loose type", type=" Insight "), "Shelf/Untyped.md": "text", "Shelf/Empty.md": "", "Shelf/Header only.md": "---\ntype: insight\n---",
        "Shelf/No line end.md": "---\ntype: insight\n---\n\n- supports [[Shelf/Zinc]]", "Shelf/Windows.md": note("Windows", "a\n- moors_to: [[Shelf/Zinc]]\n").replace("\n", "\r\n"),
        "Sources/Notes/Raw.md": source("Raw"), "Entities/Concepts/Lathe.md": note("Lathe", type="entity"),
    }


def test_the_activation_of_the_vault_is_the_same_text(side):
    async def scenario():
        async with serving() as client:
            assert (await side.same(ACTIVATION))["coverage"]["eligible_pages"] == 0
            await side.opened(client)
            assert (await side.same(ACTIVATION))["coverage"]["eligible_pages"] == 1
            await side.write(shelf_of_connections())
            for limit in (None, 0, 1, 5, 1000):
                await side.same({**ACTIVATION, "limit": limit})
            for state in STATES:
                await side.same({**ACTIVATION, "state": state, "limit": 4})
            for chosen in (["relation_debt"], ["provenance_debt", "typed_relation_debt"], ["unregistered_relation", "relation_debt"], []):
                await side.same({**ACTIVATION, "categories": chosen})
            side.ledger.set_disposition("typed_relation_debt", "quiet", why="deferred: not now")
            for more in ({}, {"state": "all"}, {"categories": ["typed_relation_debt", "relation_debt"]}):
                await side.same({**ACTIVATION, **more})
            side.ledger.set_disposition("typed_relation_debt", "normal")
            return await side.same({**ACTIVATION, "limit": 0})

    reply = asyncio.run(scenario())
    assert all(count for name, count in reply["coverage"].items() if name != "definitions_unavailable_pages"), reply["coverage"]
    assert set(reply["summary"]) == {"unregistered_relation", "provenance_debt", "typed_relation_debt", "relation_debt"}
    found = {Path(item["path"]).stem: [reason["meta"] for reason in item["reasons"]] for item in reply["items"]}
    assert [row["label"] for row in next(meta["unregistered"] for meta in found["Unit"] if "unregistered" in meta)] == ["moors_to", "floats_by"], found["Unit"]
    assert not {"Draft", "INDEX", "Old-Snapshot", "Tagged", "Raw", "Untyped"} & set(found), found
    assert side.told["served"] == 20


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_generated_pages_are_as_connected(side):
    rng = random.Random(12)
    pieces = ("- supports [[Shelf/Zinc]]", "- supports: [[Shelf/Zinc]]", "- moors_to: [[Zinc|z]]", "* Moors-To [[Zinc]]", "## Relations", "# Top", "## Claim", "### Claim", "## Question",
              "## Decision:", "- id: a-name", "- category: finding", "- relations: supports: [[Zinc]]", "- relations: drifts by: [[Zinc]], supports: [[Zinc]]", "- relations: supports", "## Claim\n- relations: drifts by: [[Zinc]]\nText", "```", "~~~",
              "`[[Zinc]]`", "[[Zinc]] [[Ash|a]]", "[[", "text", "", "", "", "- [finding] It rings", "- [moss, finding] Green ^spot", "    [[Zinc]]", "> - supports [[Zinc]]", "1. supports [[Zinc]]")

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            compared = 0
            for start in range(0, 180, 60):
                await side.write({f"Shelf/Slip {at}.md": page(f"Slip {at}", "\n".join(rng.choices(pieces, k=rng.randrange(1, 14)))) for at in range(start, start + 60)})
                reply = await side.same({**ACTIVATION, "limit": 0}, refusals=("page_unported",))
                compared += len(reply["items"]) if reply else 0
            return compared

    assert asyncio.run(scenario()) > 200
    assert side.told["served"] == 3, side.told


def test_activation_leaves_other_arguments_and_a_page_that_it_cannot_read_to_python(side, monkeypatch):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            for more in ({"categories": ["stale_review"]}, {"categories": "relation_debt"}, {"categories": [3]}, {"state": "closed"}, {"path": "Shelf/a.md"}, {"query": "x"}, {"limit": "3"}):
                await side.refused({**ACTIVATION, **more}, "args_unported")
            await side.same(ACTIVATION)
            hidden = side.root / side.managed / "Shelf/.hidden"
            hidden.mkdir(parents=True)
            # Python measures a page that only its file holds, and the store has no reading of it.
            (hidden / "Loose.md").write_text(page("Loose", "x"))
            await side.refused(ACTIVATION, "page_unported")
            (hidden / "Loose.md").unlink()

            class Worker:
                serving = staticmethod(lambda: True)
                requested, wake = set(), threading.Event()
            key = review_pass._canonical(side.root)
            monkeypatch.setitem(review_pass._WORKERS, key, Worker)
            monkeypatch.setitem(review_pass._HELD, (key, review_pass.AUDIT), object())
            await side.same(ACTIVATION)
            monkeypatch.setitem(review_pass._HELD, (key, review_pass.ACTIVATION), object())
            await side.refused(ACTIVATION, "upkeep_due")

    asyncio.run(scenario())
    assert side.told["served"] == 2


# --- What the audit finds --------------------------------------------------------------------


def opposing(*names: str) -> str:
    return "It cools slowly.\n\n## Relations\n\n" + "".join(f"- contradicts [[Shelf/{name}]]\n" for name in names)


def test_the_pages_that_lead_nowhere_are_the_same_queue(side):
    async def scenario():
        async with serving() as client:
            assert (await side.same(UNLINKED))["total"] == 0
            await side.opened(client)
            await side.write(shelf_of_connections())
            for limit in (None, 0, 1, 5, 1000):
                await side.same({**UNLINKED, "limit": limit})
            for state in STATES:
                await side.same({**UNLINKED, "state": state, "limit": 4})
            return await side.items(UNLINKED)

    items = asyncio.run(scenario())
    found = {Path(item["path"]).stem for item in items}
    assert {"Zinc", "Alone", "Claims"} <= found and not {"Linked", "Typed", "Unit", "Draft"} & found, found
    assert all([reason["category"] for reason in item["reasons"]] == ["relation_debt"] for item in items)
    assert side.told["served"] == 12


def test_a_stance_on_each_pair_of_an_item_settles_it(side):
    """The item of a page asks about each pair that its path comes first in. The owner can let both sides of one pair stand."""
    def stance(one: str, other: str, **decision) -> None:
        review_id, fingerprint = contradiction_stance.pair_identity(side.root, *(side.path(f"Shelf/{name}.md") for name in (one, other)))
        side.ledger.apply(review_id, fingerprint, **{"action": "competing", **decision})

    async def states() -> dict[str, str]:
        for state in STATES:
            for limit in (1, 25):
                await side.same({**PAIRS, "state": state, "limit": limit})
        return {Path(item["path"]).stem: item["state"] for item in (await side.same({**PAIRS, "state": "all"}))["items"]}

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Awl.md": page("Awl", opposing("Rasp", "Drill")), "Shelf/Brace.md": page("Brace", "x"), "Shelf/Rasp.md": page("Rasp", opposing("Brace")),
                              "Shelf/Drill.md": page("Drill", "x"), "Shelf/File.md": page("File", opposing("Rasp", "File"), exomem_id=IDS[1])})
            assert await states() == {"Awl": "open", "Brace": "open", "File": "open"}
            stance("Awl", "Drill", why="both hold")
            reply = await side.same(PAIRS)
            told = next(item for item in reply["items"] if Path(item["path"]).stem == "Awl")
            assert sorted("stance" in reason for reason in told["reasons"]) == [False, True] and all("pair_ref" in reason for reason in told["reasons"]), told
            stance("Awl", "Rasp", why="for two woods")
            stance("File", "Rasp")
            # Only a stance says that both sides stand.
            stance("Brace", "Rasp", action="dismiss", why="handled: one is right")
            assert await states() == {"Awl": "competing", "Brace": "open", "File": "competing"}
            told = next(item for item in (await side.same({**PAIRS, "state": "competing"}))["items"] if Path(item["path"]).stem == "Awl")
            assert told["state_detail"]["why"] == "both hold", told
            # A decision on the item comes first, and a change of either page opens the question again.
            side.ledger.apply(told["item_id"], told["fingerprint"], action="dismiss", why="settled")
            assert (await states())["Awl"] == "dismissed"
            await side.write({"Shelf/Rasp.md": page("Rasp", opposing("Brace") + "\nIt is new.\n")})
            assert await states() == {"Awl": "open", "Brace": "open", "File": "open"}

    asyncio.run(scenario())
    assert side.told["served"] == 46


# --- What lies in the vault beside the store's pages -----------------------------------------


@pytest.mark.parametrize("asked", [BACKLOG, STALE, DEBT], ids=["backlog", "stale", "activation"])
def test_files_beside_the_store_and_odd_pages(side, asked):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            make = lambda title, **front: page(title, "x", **{"type": "source" if asked is BACKLOG else "insight", "updated": days_ago(500), "captured": days_ago(50), **front})  # noqa: E731
            folder = "Sources/Notes/" if asked is BACKLOG else "Shelf/"
            await side.write({f"{folder}Slip.md": make("Slip"), f"{folder}Twice.md.md": make("Twice"),
                              f"{folder}{unicodedata.normalize('NFD', 'Café')}.md": make("Café")})
            count = len(await side.items(asked))
            assert count == (4 if asked is DEBT else 3)
            managed = side.root / side.managed
            # A stored page without its file is a page, and one whose file differs is the stored one.
            (managed / f"{folder}Slip.md").write_text("changed")
            (managed / f"{folder}Twice.md.md").unlink()
            assert len(await side.items(asked)) == count
            hidden = managed / "Shelf/.hidden"
            hidden.mkdir(parents=True)
            (hidden / "Bytes.md").write_bytes(b"\xff")
            (hidden / "notes.txt").write_text("x")
            (managed / "Shelf/.sync-conflict-1.md").write_text("x")
            (hidden / "Links.md").write_text("[[Shelf/Slip]]\n")
            os.link(hidden / "Links.md", tmp := side.root.parent / "linked.md")
            await side.refused(asked, "page_unported")
            tmp.unlink()
            assert len(await side.items(asked)) == count
            for bad, reason in ((hidden / "LOUD.MD", "name_unresolved"), (hidden / "Bad header.md", "page_unported")):
                bad.write_text("---\na: b: c\n---\nx")
                await side.refused(asked, reason)
                bad.unlink()
            link = hidden / "Symbolic.md"
            link.symlink_to(hidden / "Links.md")
            await side.refused(asked, "vault_layout")
            link.unlink()
            await side.items(asked)

    asyncio.run(scenario())
    assert side.told["served"] == 4


def test_headers_that_the_port_does_not_read_do_not_guess(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            slip = "Sources/Notes/Slip.md"
            odd = {"a list item below an empty line": "tags:\n\n- a", "an entry without a colon": "tags: [a]\nlost", "an anchor": "a: &x 1\nb: *x"}
            for name, header in odd.items():
                await side.write({slip: raw(f"type: source\ncaptured: {days_ago(12)}\n{header}")})
                reply = await side.same(BACKLOG, refusals=("page_unported",))
                assert reply is None or reply["total"] <= 1, name
            await side.write({slip: source("Slip", captured=days_ago(12))})
            await side.same(BACKLOG)

    asyncio.run(scenario())
    assert side.told["served"] >= 1


@pytest.mark.parametrize("asked", [BACKLOG, STALE, DEBT, UNLINKED, PAIRS], ids=["backlog", "stale", "activation", "unlinked", "pairs"])
def test_a_page_that_names_the_registry_of_its_words_stays_with_python(side, asked):
    """Python reads the status of such a page in the registry that it names, and an activation its relations too. The frame
    has the vault's own, so the two lists of the audit's findings take no such page, with a status or without."""
    audited = asked in (UNLINKED, PAIRS)

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            make, name = (source, "Sources/Notes/Slip.md") if asked is BACKLOG else (page, "Shelf/Slip.md")
            days = {"captured": days_ago(50), "updated": days_ago(500)}
            # Without a pair that some page asserts, neither side reads a page.
            if asked is PAIRS:
                await side.write({"Shelf/Rasp.md": page("Rasp", "x"), "Shelf/Awl.md": page("Awl", opposing("Rasp"))})
            await side.write({name: make("Slip", "The kiln cools slowly.", registry_scope="quay", **days)})
            if asked is DEBT:
                counted = json.loads(await asyncio.to_thread(side.python, asked))["coverage"]
                assert counted["definitions_unavailable_pages"] == 1, "control: Python measures no relation of the page"
            if asked is DEBT or audited:
                await side.refused(asked, "page_unported")
            else:
                await side.same(asked)
            await side.write({name: make("Slip", "The kiln cools slowly.", registry_scope="quay", status="laid-up", **days)})
            await side.refused(asked, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == (0 if asked is DEBT or audited else 1)


@pytest.mark.parametrize("asked", [BACKLOG, STALE, DEBT, UNLINKED, PAIRS], ids=["backlog", "stale", "activation", "unlinked", "pairs"])
def test_a_saved_page_that_waits_for_its_index_stays_with_python(side, asked, monkeypatch):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.same(asked)
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(reads.save, side.root, f"{side.managed}Shelf/Fresh.md", page("Fresh", "x", updated=days_ago(500)))
                await reads.landed(side.root, f"{side.managed}Shelf/Fresh.md")
                assert reads.underived(side.root, f"{side.managed}Shelf/Fresh.md"), "the case has a page that its index has not reached"
                await side.refused(asked, "derivation_behind")

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_conclusion_that_only_its_file_holds_stays_with_python(side):
    """Python meets such files in the order of the disk, and the rows settle the id of none of them."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Slip.md": page("Slip", "x", updated=days_ago(500))})
            hidden = side.root / side.managed / "Shelf/.hidden"
            hidden.mkdir(parents=True)
            # A file that gives no finding of its own still links the page.
            (hidden / "Young.md").write_text(page("Young", "[[Shelf/Slip]]", updated=days_ago(1)))
            items = await side.items(STALE)
            assert [item["reasons"][0]["meta"]["inbound_count"] for item in items] == [1]
            (hidden / "Old.md").write_text(page("Old", "x", updated=days_ago(500)))
            await side.refused(STALE, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == 1


@pytest.mark.parametrize("rule", ["access", "governance"])
@pytest.mark.parametrize("asked", [BACKLOG, STALE, ACTIVATION, UNLINKED, PAIRS], ids=["backlog", "stale", "activation", "unlinked", "pairs"])
def test_a_rule_that_comes_during_the_walk_leaves_the_review_to_python(side, engine, rule, asked):  # noqa: F811
    """The engine stands still where it lists the receipts of the corrections, after it let the request in."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Sources/Notes/Slip.md": source("Slip", captured=days_ago(50)), "Shelf/Slip.md": page("Slip", "x", updated=days_ago(500))})
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            for at in range(20_000):
                (receipts / f"note {at}.txt").touch()
            rules = access.access_config_path(side.root) if rule == "access" else policy.governance_root(side.root) / "rules" / "shelf.yaml"
            await side.same(asked)
            for _ in range(20):
                (receipts / "note 0.txt").rename(receipts / "note.txt")
                (receipts / "note.txt").rename(receipts / "note 0.txt")
                frame = await asyncio.to_thread(side.frame)
                frame["state"] |= sent(side.root, asked["mode"])
                with reviews.held_at(receipts, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "review", asked, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("excluded:\n  - Shelf/\n")
                served = await asking
                if during:
                    break
            assert during and (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_folder_on_another_mount_stays_with_python(side, engine, runtime_dir, tmp_path):  # noqa: F811
    enter = ["unshare", "-Urm"]
    try:
        able = subprocess.run([*enter, "true"], capture_output=True, timeout=30, check=False).returncode == 0
    except FileNotFoundError:
        able = False
    if not able:
        pytest.skip("this machine lets no test make a mount of its own (`unshare -Urm`)")

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Sources/Notes/Slip.md": source("Slip", captured=days_ago(50))})
            hung = side.root / side.managed / "Shelf/.hung"
            hung.mkdir(parents=True)
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            (elsewhere / "Loose.md").write_text("[[Sources/Notes/Slip]]\n")
            await side.same(BACKLOG)
            address = runtime_dir / "mounted.sock"
            started = [engine[0].args[0], "--socket", address, "--memory-grant-bytes", "1", "--watch-stdin"]
            process = subprocess.Popen([*enter, "sh", "-ec", 'mount --bind "$1" "$2"; shift 2; exec "$@"', "sh", elsewhere, hung, *started], stdin=subprocess.PIPE)
            try:
                ends = time.monotonic() + 60
                while not address.exists():
                    assert process.poll() is None and time.monotonic() < ends, "the engine did not start"
                    await asyncio.sleep(0.01)
                side.engine = read_engine_client.ReadEngineClient(address, **PATIENT)
                side.engine.reopen_store(1)
                await side.refused(BACKLOG, "vault_layout")
            finally:
                process.stdin.close()
                process.wait(timeout=60)

    asyncio.run(scenario())
    assert side.told == {"served": 1, "vault_layout": 1}


# --- What the engine leaves to Python --------------------------------------------------------


@pytest.mark.parametrize("asked", [BACKLOG, STALE, UNLINKED, PAIRS], ids=["backlog", "stale", "unlinked", "pairs"])
def test_every_other_caller_and_argument_stays_with_python(side, asked, monkeypatch):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Sources/Notes/Slip.md": source("Slip", captured=days_ago(50)), "Shelf/Slip.md": page("Slip", "x", updated=days_ago(500))})
            await side.same({**asked, "path": None, "categories": None})
            for more in ({"state": "closed"}, {"state": 3}, {"limit": 2.5}, {"limit": "3"}, {"categories": ["stale_review"]}, {"categories": []}, {"path": "Shelf/Slip.md"},
                         {"path": ""}, {"query": "x"}, {"continuation": "x"}, {"family": "x"}, {"window_days": 3}, {"unknown": True}):
                await side.refused({**asked, **more}, "args_unported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(asked, "not_owner", principal=who(is_owner=False))
            await side.refused(asked, "connector_boundary", principal=who(unrestricted=False))
            held = lambda **change: lambda state: {**state, "read": {**state["read"], "vault": {**state["read"]["vault"], **change}}}  # noqa: E731
            await side.refused(asked, "governance", state=held(policy_empty=False))
            await side.refused(asked, "file_mode", state=held(store_mode=False))
            await side.refused(asked, "vault_layout", state=held(layout="unmanaged"))
            for part in ("queue", "audit" if asked in (UNLINKED, PAIRS) else "review", "search"):
                await side.refused(asked, "bad_frame", state=lambda state, part=part: {name: sent for name, sent in state.items() if name != part})
            await side.refused(asked, "deadline", budget_ms=lambda _budget: 1)
            # A read-only place changes which pages owe a review.
            rules = access.access_config_path(side.root)
            rules.parent.mkdir(parents=True, exist_ok=True)
            rules.write_text("readonly:\n  - Shelf/\n")
            await side.refused(asked, "governance")
            rules.unlink()

            class Worker:
                serving = staticmethod(lambda: True)
                requested, wake = set(), threading.Event()
            key = review_pass._canonical(side.root)
            monkeypatch.setitem(review_pass._WORKERS, key, Worker)
            await side.same(asked)
            monkeypatch.setitem(review_pass._HELD, (key, review_pass.AUDIT), object())
            await side.refused(asked, "upkeep_due")

    asyncio.run(scenario())
    assert side.told["served"] == 2
