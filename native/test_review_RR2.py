"""An outside review of the rare reads of the engine: reviews, pages and suggestions, against Python on the same vault.

The first tests hold the defects that the review found, and each says what a person would see. The next ones hold rules that
no other test noticed when they were broken on purpose. The last one makes vaults and calls from a fixed seed.
``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_review_RR2.py``
"""

from __future__ import annotations

import asyncio
import functools
import json
import os
import random
import sqlite3
import time
import unicodedata
from collections import Counter
from contextlib import closing
from pathlib import Path
from urllib.parse import quote

import pytest
import test_unit_links_parity as unit_links
from test_read_page_parity import engine_read, python_read, vault_root  # noqa: F401
from test_review_parity import (  # noqa: F401
    Side,
    built_engine,
    chain,
    coordinator_url,
    engine,
    page,
    release,
    runtime_dir,
    side,
)
from test_search_parity import engine_search, python_search, serving, settled
from test_suggest_parity import engine_suggest, python_suggest
from test_unit_links_parity import LIGHTS, PIERS, link, ref

from evermatter import access, commands, get_page, read_engine_client, source_corrections, vault
from evermatter.cli_ops import OpError
from evermatter.collection_store import connection
from evermatter.vault_store import derive
from evermatter.vault_store import media as store_media

pytestmark = pytest.mark.timeout(400)


def text(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def recorded(served) -> set[str]:
    return {record["path"] for record in served.records}


def excluded(side: Side, *below: str):  # noqa: F811
    """The access rules that hide these pages. A rule can come after the engine looked, and the door then has the records."""
    rules = access.access_config_path(side.root)
    rules.write_text("excluded:\n" + "".join(f"  - {path}\n" for path in below), encoding="utf-8")
    return rules


# --- What the review found -------------------------------------------------------------------


@pytest.mark.parametrize("spelled", ["Shelf/Copper kettle.MD", "Copper kettle.Md", "Shelf/Copper kettle.md.md"])
def test_a_successor_whose_link_writes_the_ending_otherwise_is_still_the_next_version(side, spelled):  # noqa: F811
    """A person asks for the versions of a page that was replaced. An engine that cuts only one `.md` in small letters from a
    link finds no page by the file's name, and the person reads that the page never had another version."""
    async def scenario():
        async with serving():
            await side.write({"Shelf/Walnut plane.md": page("Walnut plane", "An old one.", superseded_by=f"[[{spelled}]]"),
                              "Shelf/Copper kettle.md": page("Copper kettle", "The new one.")})
            asked = {"mode": "evolution", "path": side.path("Shelf/Walnut plane.md")}
            oracle = json.loads(await asyncio.to_thread(side.python, asked))
            assert len(oracle["timelines"][0]["versions"]) == 2, "control: Python follows the link"
            served = await asyncio.to_thread(side.ask, asked)
            assert served.status == "served" and text(served.reply) == text(oracle), served

    asyncio.run(scenario())


@pytest.mark.parametrize("spelled", ["Copper kettle.MD", "Copper kettle.md.md"])
def test_a_search_shows_the_title_of_a_link_that_writes_the_ending_otherwise(side, spelled):  # noqa: F811
    """A person reads the raw spelling of a link in a search result, where Python shows the title of the page."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Walnut plane.md": page("Walnut plane", f"A numbat sat by [[{spelled}]] all day."),
                              "Shelf/Copper kettle.md": page("Kettle of copper", "It boils.")})
            asked = {"query": "numbat"}
            oracle = await python_search(client, asked)
            assert "[[Kettle of copper]]" in oracle["hits"][0]["excerpt"], "control: Python shows the title"
            served = await asyncio.to_thread(engine_search, side.engine, side.root, asked)
            assert served.status == "served" and text(served.reply["hits"][0]["excerpt"]) == text(oracle["hits"][0]["excerpt"]), served

    asyncio.run(scenario())


def test_the_page_that_a_topic_was_found_by_has_a_record(side):  # noqa: F811
    """A rule that hides a page comes while the reply is on its way. The person still reads the page's path in
    `topic_anchor` when the door was never told to ask about that page. A page that names the one that it replaces, while
    that one names another successor, leads to the chain and is no version of it."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({
                "Shelf/Walnut plane.md": page("Walnut plane", "The quollwort plane.", supersedes="[[Shelf/Copper kettle]]"),
                "Shelf/Copper kettle.md": page("Copper kettle", "Older.", superseded_by="[[Shelf/Brass lantern]]"),
                "Shelf/Brass lantern.md": page("Brass lantern", "Another one."),
            })
            asked = {"mode": "evolution", "query": "quollwort"}
            oracle = json.loads(await asyncio.to_thread(side.python, asked))
            found = side.path("Shelf/Walnut plane.md")
            assert found in {timeline["topic_anchor"] for timeline in oracle["timelines"]}
            served = await asyncio.to_thread(side.ask, asked)
            assert served.status == "served" and text(served.reply) == text(oracle)
            rules = excluded(side, "Shelf/Walnut plane.md")
            assert found not in await asyncio.to_thread(side.python, asked), "control: Python names no page that a rule hides"
            rules.unlink()
            assert found in recorded(served)

    asyncio.run(scenario())


def test_the_chains_that_a_topic_only_counts_have_records(side):  # noqa: F811
    """A rule hides two chains while the reply is on its way. The person still reads that 3 chains exist, not 1, when no page
    of the chains that are cut off has a record."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            pages = {}
            for noun in ("Lantern", "Adze", "Kettle"):
                pages |= chain(noun, 2, lambda at, noun=noun: f"# {noun} {at}\n\nThe workshop zebrawood of the {noun} {at}.\n")
            await side.write(pages)
            asked = {"mode": "evolution", "query": "zebrawood", "limit": 1}
            oracle = json.loads(await asyncio.to_thread(side.python, asked))
            assert "showing 1 of 3 chains" in oracle["truncation"][0]
            served = await asyncio.to_thread(side.ask, asked)
            assert served.status == "served" and text(served.reply) == text(oracle)
            shown = {version["path"] for version in oracle["timelines"][0]["versions"]}
            cut = [path for path in pages if side.path(path) not in shown]
            rules = excluded(side, *cut)
            assert "of 3 chains" not in await asyncio.to_thread(side.python, asked), "control: Python counts no hidden chain"
            rules.unlink()
            missing = {path.rsplit(" ", 1)[0] for path in cut if side.path(path) not in recorded(served)}
            assert not missing, f"no record of the chains {missing}"

    asyncio.run(scenario())


def test_the_links_that_a_unit_only_counts_have_records(vault_root, engine):  # noqa: F811
    """A rule hides the twelfth page that a unit links while the reply is on its way. The person still reads `total: 12` when
    only the pages of the links that the reply shows have a record."""
    engine_client = read_engine_client.ReadEngineClient(engine[1])
    engine_client.reopen_store(1)

    async def scenario():
        async with serving() as client:
            for rel, body in {**unit_links.OVERLAYS, **unit_links.PAGES}.items():
                await asyncio.to_thread(unit_links.save, vault_root, rel, body)
            await settled(vault_root, list(unit_links.PAGES))
            link(vault_root, "many", [("supports", pier, ref(100 + at), None) for at, pier in enumerate(PIERS)])
            asked = {"page": LIGHTS, "options": {"unit_ref": f"evermatter://memory/{unit_links.identity(1)}#many"}}
            oracle = await python_read(client, asked, current=vault_root)
            assert oracle["stored_relationships"]["total"] == 12
            served = await asyncio.to_thread(engine_read, engine_client, vault_root, asked)
            assert served.status == "served" and text(served.reply) == text(oracle)
            rules = access.access_config_path(vault_root)
            rules.write_text(f"excluded:\n  - {PIERS[11].removeprefix('Knowledge Base/')}\n", encoding="utf-8")
            hidden = await python_read(client, asked, current=vault_root)
            assert hidden["stored_relationships"]["total"] == 11, "control: Python counts no page that a rule hides"
            rules.unlink()
            assert set(PIERS) <= recorded(served)

    asyncio.run(scenario())


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_the_history_of_a_source_without_an_id_is_the_reply_that_python_gives(side):  # noqa: F811
    """Python leaves the `evidence_version` out of this reply together with the versions, which it shows only for a page
    with an id (`egress._postfilter`). An engine that leaves out the versions alone gives the reader a field more."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Sources/Notes/Brass lantern.md": page("Brass lantern", "It hangs.", type="source")})
            for part in ("text", "units", "history"):
                asked = {"page": side.path("Sources/Notes/Brass lantern.md"), **({} if part == "text" else {"part": part})}
                oracle = await python_read(client, asked, current=side.root)
                served = await asyncio.to_thread(engine_read, side.engine, side.root, asked)
                assert served.status == "served" and text(served.reply) == text(oracle), part

    asyncio.run(scenario())


# --- Rules that no other test noticed when they were broken ----------------------------------


def test_a_timeline_has_a_record_of_each_version_that_it_leaves_out_and_of_the_log(side, monkeypatch):  # noqa: F811
    """The span gives the dates and the number of all versions, and a reason comes from the log. Without their records a
    rule that hides one of them would not stop the reply."""
    monkeypatch.setenv("EVERMATTER_EVOLUTION_MAX_VERSIONS", "2")

    async def scenario():
        async with serving():
            pages = chain("Walnut plane", 5)
            log = "# Log\n\n## [2026-05-03] replace | Shelf/Walnut plane 5\n\noak is heavier\n"
            await side.write({**pages, "log.md": log})
            asked = {"mode": "evolution", "path": side.path("Shelf/Walnut plane 4.md")}
            oracle = json.loads(await asyncio.to_thread(side.python, asked))
            timeline, = oracle["timelines"]
            assert timeline["span"]["n_versions"] == 5 and len(timeline["versions"]) == 2 and "oak is heavier" in text(timeline)
            served = await asyncio.to_thread(side.ask, asked)
            assert served.status == "served" and text(served.reply) == text(oracle)
            assert recorded(served) == {side.path(path) for path in (*pages, "log.md")}

    asyncio.run(scenario())


def test_a_review_beside_a_page_without_rows_is_never_the_older_text(side, monkeypatch):  # noqa: F811
    """The store keeps the bytes of a page that it cannot index, and the index keeps what stood there before. Python reads the
    bytes. The engine may leave such a review to Python, and may not give the chain that the page left."""
    changed, bad = side.path("Shelf/Walnut plane 2.md"), set()
    derived = derive.derive_paths

    def failing(tx, root, **named):
        if bad & {*named["written"], *named["removed"]}:
            raise RuntimeError("no rows for this page")
        return derived(tx, root, **named)

    monkeypatch.setattr(derive, "derive_paths", failing)

    def failed() -> bool:
        with closing(sqlite3.connect(f"file:{connection.store_path(side.root)}?mode=ro", uri=True)) as store:
            row = store.execute("SELECT failed_code FROM store_derivation_queue WHERE path = ?", (changed,)).fetchone()
        return row is not None and row[0] is not None

    def save() -> None:
        write = vault.PlannedWrite(path=side.root / changed, content=page("Walnut plane 2", "Elm.", superseded_by="[[Copper kettle]]"))
        vault.batch_atomic_write([write], vault_root=side.root)

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({**chain("Walnut plane", 3), "Shelf/Copper kettle.md": page("Copper kettle", "It boils.")})
            bad.add(changed)
            await asyncio.to_thread(store_media.on_store_thread, side.root, save)
            ends = time.monotonic() + 60
            while not failed():
                assert time.monotonic() < ends, "the page never failed"
                await asyncio.sleep(0.1)
            for asked in ({"path": changed}, {"path": side.path("Shelf/Walnut plane 3.md")}, {"query": "walnut plane"}):
                asked = {"mode": "evolution", **asked}
                oracle = json.loads(await asyncio.to_thread(side.python, asked))
                served = await asyncio.to_thread(side.ask, asked)
                assert served.status == "not_served" or text(served.reply) == text(oracle), asked

    asyncio.run(scenario())


def captured(title: str, words: str, at: int) -> str:
    return page(title, f"# {title}\n\nCopied from a desk.\n\n## Capture\n\n{words}\n", type="source", source_type="session",
                exomem_id=f"00000000-0000-4000-8000-{at:012d}")


def test_a_page_that_does_not_say_which_source_it_replaces_does_not_speak_for_it(side):  # noqa: F811
    """A receipt names the page that speaks for a taken back Source. That page must name the Source too, or a note would
    rest on words that nobody gave in place of the old ones. Python goes on without the Source and says so."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)

            async def saved(title: str, words: str, **options) -> str:
                made = await client.call_tool("save_source", {"title": title, "source_kind": "session", "content": words, **options})
                return made.structured_content["path"]

            old = await saved("Shelf as first told", "The lantern shelf is twelve steps long.")
            kelp = await saved("Kelp talk", "Kelp was the talk of the harbor.")
            read = (await client.call_tool("read_page", {"page": old})).structured_content
            new = await saved("Lantern shelf", "The lantern shelf is ten steps long.", options={"correction": {
                "supersedes": read["ref"], "expected_hash": read["content_hash"], "reason": "It was shorter."}})
            await settled(side.root, [old, kelp, new])
            asked = {"sources": [kelp, old]}
            assert "ten steps" in text(await asyncio.to_thread(python_suggest, side.root, asked)), "control: it speaks for the old one"
            named = (side.root / new).read_text(encoding="utf-8")
            other = (await client.call_tool("read_page", {"page": kelp})).structured_content["ref"]
            assert named.count(read["ref"]) == 1
            await side.write({new.removeprefix(side.managed): named.replace(read["ref"], other)})
            oracle = await asyncio.to_thread(python_suggest, side.root, asked)
            assert "ten steps" not in text(oracle)
            served = await asyncio.to_thread(engine_suggest, side.engine, side.root, asked)
            assert served.status == "not_served" or text(served.reply) == text(oracle)

    asyncio.run(scenario())


@pytest.mark.parametrize("shape", [{"path": "Shelf/Oak shelf.md"}, {}])
def test_the_page_whose_tags_were_asked_has_a_record_without_a_tag_too(side, shape):  # noqa: F811
    """`No tags on this page` says that the page is there. A review of all pages names those with a tag alone."""
    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak shelf.md": page("Oak shelf", "No tag."), "Shelf/Copper kettle.md": page("Copper kettle", "Hot <!-- tool:saw -->")})
            asked = {"mode": "provenance", **{key: side.path(path) for key, path in shape.items()}}
            oracle = json.loads(await asyncio.to_thread(side.python, asked))
            served = await asyncio.to_thread(side.ask, asked)
            assert served.status == "served" and text(served.reply) == text(oracle)
            assert side.path(shape.get("path", "Shelf/Copper kettle.md")) in recorded(served)

    asyncio.run(scenario())


# --- Vaults and calls from a seed ------------------------------------------------------------

#: How long one run of the generator takes for each layout, and its seed. A longer hunt sets them.
SECONDS = float(os.environ.get("EVERMATTER_RR2_SECONDS", "16"))
SEED = int(os.environ.get("EVERMATTER_RR2_SEED", "2"))
#: Where a longer hunt keeps what it found, with the vault of each difference.
KEPT = os.environ.get("EVERMATTER_RR2_KEPT")

PLAIN = ("Walnut plane", "Copper kettle", "Brass lantern", "Harbor bench", "Oak shelf", "Tide notes", "Zinc and tin", "Rope 100",
         "Birch bow", "Ash elm", "walnut Plane", "Reed box", "Garden wall", "Orchard gate", "Mets õunapuu", "Ämber Straße")
STRANGE = ("Старый мост", "ελιά κήπου", "ΟΔΟΣ λιμάνι", "桜の庭 道", "شجرة زيتون", "Cafe\u0301 quay", "Oak (old) shelf", "Tide v1.2 notes",
           "Zinc & tin", "Birch's bow", "Garden İris", "Reed_pen box")
FOLDERS = ("Shelf", "Shelf/Deep", "Notes/Insights", "Sources/Sessions", "Sources/Notes", "Ämt", "_archive", "Loft One")
WORDS = "walnut copper lantern harbor bench rope tide cedar plane kettle quay orchard garden wall the of a".split()
FOREIGN = "мост õun ελιά 桜 İris STRASSE".split()
#: How a link writes its page: by the path `p`, the file's name `s`, the whole path `m`, and in other letters.
SPELLED = ("{p}", "{s}", "{p}.md", "{s}.md", "{m}", "{m}.md", "{p}#Top", "{s}|the other", "{P}", "{S}", "{p}^x", "/{p}", "{p}/", "./{p}",
           "{q}", " {s} ", "{b}", "{t}", "{p}\u00a0", "{d}")


class Maker:
    """The pages and the calls of one vault. `odd` says how many of them are strange."""

    def __init__(self, side: Side, rng: random.Random, odd: float) -> None:  # noqa: F811
        self.side, self.rng, self.odd = side, rng, odd
        self.pages: dict[str, str] = {}
        self.units: list[tuple[str, str]] = []
        self.made = 0

    def rarely(self, share: float = 1.0) -> bool:
        return self.rng.random() < self.odd * share

    def words(self, count: int) -> str:
        return " ".join(self.rng.choice(FOREIGN if self.rarely(0.3) else WORDS) for _ in range(count))

    def name(self) -> str:
        return self.rng.choice(STRANGE if self.rarely() else PLAIN)

    def path(self) -> str:
        sources = [path for path in self.pages if path.startswith("Sources/")]
        return self.rng.choice(sources if sources and self.rng.random() < 0.25 else [*self.pages, "Shelf/No such page.md"])

    def target(self) -> str:
        base = self.path()[:-3]
        stem = base.rsplit("/", 1)[-1]
        spelled = self.rng.choice(SPELLED if self.rarely(0.6) else SPELLED[:8])
        return spelled.format(p=base, s=stem, m=self.side.path(base), P=base.upper(), S=stem.upper(), q=quote(base), t=stem.replace(" ", "-"),
                              b=base.replace("/", "\\"), d=unicodedata.normalize("NFD", base))

    def link(self) -> str:
        return f"[[{self.target()}]]"

    def line(self) -> str:
        rng = self.rng
        kind = rng.randrange(12 if self.rarely(2) else 9)
        if kind < 3:
            return self.words(rng.randint(1, 25)) + "."
        if kind < 5:
            return f"See {self.link()} and {self.link()}, {self.words(3)}"
        if kind == 5:
            return rng.choice(("## Decision", "## Why:", "### Summary", "## Capture", "## Odds and ends", "## Observations", "## Claims", "#Bad"))
        if kind == 6:
            label = rng.choice(("finding", "fact", "decision", "Finding", "risk", "no such"))
            return f"- [{label}] {self.words(rng.randint(2, 9))} {rng.choice(('', '#tool', '(old)'))} {rng.choice(('', '^oak', '^elm'))}".rstrip()
        if kind == 7:
            return f"- {rng.choice(('supports', 'depends_on', 'relates_to', 'supersedes'))} {self.link()}"
        if kind == 8:
            tag = rng.choice(("tool:saw", "Bench:Quay", "conv:2026-01-02", "shop:a:b tool:plane", "tool:é x"))
            return f"{self.words(2)} <!-- {tag} -->"
        if kind == 9:
            return f"~~~ text\n{self.link()} <!-- tool:hidden -->\n{rng.choice(('~~~', '```', ''))}"
        if kind == 10:
            return f"`{self.link()}` [a](b) {rng.choice((chr(0x2028), chr(0xa0), chr(0x200b), chr(9), 'e' + chr(0x301)))}"
        return "<!-- exomem-origin a:b -->"

    def body(self, title: str) -> str:
        lines = [self.line() + self.rng.choice(("", "\n")) for _ in range(self.rng.randint(1, 9))]
        return "\n".join(([f"# {title}\n"] if self.rng.random() < 0.7 else []) + lines) + "\n"

    def page(self, path: str) -> str:
        rng = self.rng
        self.made += 1
        title = path.rsplit("/", 1)[-1][:-3] if rng.random() < 0.85 else self.name()
        front = {"title": title, "type": rng.choice(("insight", "insight", "insight", "note", "decision")), "updated": rng.choice(("2026-02-03", "2025-11-30"))}
        if path.startswith("Sources/"):
            front |= {"type": "source", "source_type": rng.choice(("session", "session", "article", "chat", *((7, None) if self.rarely() else ())))}
            if rng.random() < 0.4:
                front |= {"collection_path": rng.choice(("old//desk/./a.txt", "a.txt")), "domain": rng.choice(("sea", " "))}
        elif self.rarely(0.5):
            front["type"] = rng.choice(("Insight", "nothing", "source"))
        if rng.random() < 0.7:
            front["exomem_id"] = f"00000000-0000-4000-8000-{self.made:012d}"
        if rng.random() < 0.6:
            front["status"] = rng.choice(("active", "superseded", "draft", "Active", "7"))
        if self.rarely():
            front["updated"] = rng.choice(("", "2026-13-40", "2025-01"))
        for key, share in (("superseded_by", 0.5), ("supersedes", 0.45), ("sources", 0.3)):
            if rng.random() < share:
                link = self.link()
                front[key] = rng.choice((link, [link], [link, "[[x y]]"]))
        if self.rarely():
            front.pop(rng.choice([*front]))
        header = "".join(f"{key}: {json.dumps(value, ensure_ascii=False)}\n" for key, value in front.items())
        if self.rarely():
            header += rng.choice(("as_of: 2026-01-02\n", "count: 123456789012345678901234567890\n", "at: 2026-01-01T10:00:00Z\n", "x: true\n"))
        whole = self.body(title) if self.rarely(0.3) else f"---\n{header}---\n\n{self.body(title)}"
        return whole.replace("\n", "\r\n") if self.rarely(0.3) else whole

    def log(self) -> str:
        rng = self.rng
        entries = [f"## [{rng.choice(('2026-02-01', '2026-02-02T10:00:00Z'))}] {rng.choice(('replace', 'edit'))} | {self.path()[:-3]}\n\n"
                   f"{rng.choice(('', 'It SUPERSEDES the last. '))}{self.words(3)}\n" for _ in range(rng.randint(0, 8))]
        return "\n".join(["# Log\n", *entries])

    async def change(self) -> None:
        """Save some pages, and sometimes remove one, or put a receipt for a replaced Source or take one away."""
        rng, side = self.rng, self.side  # noqa: F811
        for _ in range(rng.choice((1, 2, 4)) if self.pages else 1):
            batch = {}
            for _ in range(1 if self.pages else 16):
                again = self.pages and (rng.random() < 0.3 or len(self.pages) > 45)
                path = rng.choice([*self.pages]) if again else f"{rng.choice(FOLDERS)}/{self.name()}{rng.choice(('', ' 2', ' 3'))}.md"
                # Two names that differ in their case alone are one file on some disks, and the store refuses the second.
                if all(path == other or path.casefold() != other.casefold() for other in (*self.pages, *batch)):
                    batch[path] = path
            known = set(self.pages)
            self.pages |= batch
            written = {path: self.page(path) for path in batch}
            try:
                await side.write(written)
                self.pages |= written
            except (vault.PathGuardError, OpError):  # The store refuses some names; they make no page.
                self.pages = {path: held for path, held in self.pages.items() if path in known}
        if rng.random() < 0.4:
            await side.write({"log.md": self.log()})
        if rng.random() < 0.4 and (removable := [path for path in self.pages if not path.startswith("Sources/")]):
            path = rng.choice(removable)
            await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: commands.op_delete(
                side.root, path=side.path(path), confirm=True, allow_curated=True, force_orphan=True, force_superseded=True))
            self.pages.pop(path)
        receipts = source_corrections.receipt_root(side.root)
        receipts.mkdir(parents=True, exist_ok=True)
        if rng.random() < 0.4:
            (receipts / f"00000000-0000-4000-8000-{rng.randint(1, self.made):012d}.json").write_text("{}")
        elif (held := sorted(receipts.glob("*.json"))) and rng.random() < 0.5:
            rng.choice(held).unlink()
        await settled(side.root, [side.path(path) for path in self.pages])

    def call(self) -> tuple[str, str, dict]:
        """An operation, the name of its shape and its arguments."""
        rng, path = self.rng, self.side.path(self.path())
        # Python reads a page of the layout without a managed folder by itself: the engine refuses each one.
        kind = rng.choice(("versions", "versions", "topic", "tags", "all tags", "links", "draft", "note", "note", *(("page",) * 4 if self.side.managed else ())))
        if kind == "versions":
            return "review", kind, {"mode": "evolution", "path": path}
        if kind == "topic":
            return "review", kind, {"mode": "evolution", "query": rng.choice((self.words(rng.randint(1, 3)), self.name())), "limit": rng.choice((None, 1, 2, 0, 30))}
        if kind == "tags":
            return "review", kind, {"mode": "provenance", "path": path}
        if kind == "all tags":
            return "review", kind, {"mode": "provenance", **rng.choice(({}, {"key": "tool"}, {"tag": "tool:saw"}, {"value": "é"}, {"tag": "BENCH"}))}
        if kind == "links":
            return "suggest", kind, {"operation": "suggest-links", "path": path, **rng.choice(({}, {"limit": 3}, {"scope": "vault"}))}
        if kind == "draft":
            body = rng.choice(({}, {"draft_body": f"{self.words(4)} {self.link()}\n"}, {"draft_body": self.body("Draft")}))
            return "suggest", kind, {"operation": "suggest-links", "draft_title": self.words(rng.randint(1, 3)), **body, **rng.choice(({}, {"limit": 1}, {"limit": 60}))}
        if kind == "note":
            sources = [rng.choice((self.link(), self.target(), self.side.path(self.path()))) for _ in range(rng.choice((1, 1, 2, 3, 7)))]
            return "suggest", kind, {"sources": sources, **rng.choice(({}, {}, {"suggested_title": "é \" x"}))}
        if self.units and rng.random() < 0.25:
            page, unit = rng.choice(self.units)
            return "read", "page unit", {"page": page, "options": {"unit_ref": unit}}
        shape = rng.choice(({}, {"part": "units"}, {"part": "units"}, {"part": "history"}, {"options": {"frontmatter_only": True}},
                            {"options": {"include_raw": True}}, {"options": {"offset": 5}}))
        return "read", "page", {"page": rng.choice((path, path, path, self.target())), **shape}


async def answers(side: Side, client, operation: str, args: dict):  # noqa: F811
    """Python's reply, or None where it raises, and the engine's."""
    def python():
        try:
            return json.loads(side.python(args)) if operation == "review" else python_suggest(side.root, args)
        except (ValueError, get_page.GetError):
            return None

    if operation == "read":
        oracle = await python_read(client, args, current=side.root)
        return oracle, await asyncio.to_thread(engine_read, side.engine, side.root, args)
    ask = side.ask if operation == "review" else functools.partial(engine_suggest, side.engine, side.root)
    return await asyncio.to_thread(python), await asyncio.to_thread(ask, args)


def named(kind: str, reply) -> set[str]:
    """The pages that a reply names in its own fields."""
    if kind in ("versions", "topic"):
        return {path for timeline in reply["timelines"]
                for path in (timeline["topic_anchor"], *(version["path"] for version in timeline["versions"]))}
    if kind in ("tags", "all tags"):
        return {finding["path"] for finding in reply["findings"]}
    if kind == "note":
        return {*reply["suggested_connections"], *(f"{path}.md" for path in reply["suggested_sources"])}
    if kind in ("links", "draft"):
        return {item["path"] for item in reply}
    return {reply["path"]} if "path" in reply else set()


def test_generated_vaults_and_calls_agree(side):  # noqa: F811
    """Pages are saved, removed and replaced while the engine runs, and each call goes to both sides."""
    rng = random.Random(f"{SEED} {side.managed}")
    maker = Maker(side, rng, rng.choice((0.0, 0.05, 0.3)) if KEPT else 0.05)
    told, wrong = Counter(), []

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            ends = time.monotonic() + SECONDS
            while time.monotonic() < ends:
                await maker.change()
                for _ in range(30):
                    operation, kind, args = maker.call()
                    for attempt in range(3):
                        oracle, served = await answers(side, client, operation, args)
                        # Work of the service between the two calls can change the vault.
                        if served.status != "served" or text(served.reply) == text(oracle):
                            break
                        await asyncio.sleep(0.3 * (attempt + 1))
                    told[kind, served.status if served.status == "served" else served.reason] += 1
                    if served.status == "error" or (served.status == "served" and (
                            text(served.reply) != text(oracle) or not named(kind, oracle) <= recorded(served))):
                        wrong.append({"kind": kind, "args": args, "python": oracle, "engine": served.reply, "reason": served.reason,
                                      "records": sorted(recorded(served)), "pages": dict(maker.pages)})
                    elif served.status == "served" and args.get("part") == "units":
                        maker.units = [*maker.units, *((args["page"], unit["unit_ref"]) for unit in oracle.get("units", []))][-60:]
                    if time.monotonic() > ends:
                        break

    try:
        asyncio.run(scenario())
    finally:
        if KEPT:
            kept = {"odd": maker.odd, "told": {" ".join(key): count for key, count in sorted(told.items())}, "wrong": wrong}
            Path(f"{KEPT}-{SEED}-{'nested' if side.managed else 'root'}.json").write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
    assert not wrong, json.dumps(wrong[0], ensure_ascii=False, indent=1)
    served = {kind for kind, status in told if status == "served"}
    assert {"versions", "tags"} <= served and served & {"links", "draft", "note"} and ("page" in served or not side.managed), told
    assert sum(count for (_, status), count in told.items() if status == "served") > 25, told
