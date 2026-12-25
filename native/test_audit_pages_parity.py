"""Compare the engine's audit of a page's size, place, name and facets with Python's.

Python is the oracle: ``commands.op_audit`` on the same vault. A reply must be the same text, with the keys in Python's
order at every depth. Every case that the engine leaves to Python names the reason, and each test counts what the engine
served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import datetime
import hashlib
import importlib
import json
import random
import sys
import types
from collections import Counter
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from read_conformance.drawn_reviews import KINDS  # noqa: E402
from test_audit_dates_parity import Audit, ago, header  # noqa: E402
from test_drift_parity import page, put, shapes  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
    underived,
)
from test_review_parity import LAYOUTS, held_at  # noqa: E402
from test_search_parity import serving  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    commands,
    init,
    name_drift,
    note_cohesion,
    ownership_review,
    ownership_rotation,
    read_engine_audit_pages_state,
    read_engine_client,
    read_engine_search_state,
    relocate,
    source_corrections,
    vault,
)
from evermatter.collection_store import connection, ownership  # noqa: E402
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import derivation  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# As in `test_review_parity`: held by the module, the shared fixtures isolate its tests with and without `-p conftest`.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

COHESION = "note_cohesion"
OWNERSHIP = "ownership_review"
FACETS = "entity_facet_unaddressed"
NAMES = "name_drift"
FOUR = [COHESION, OWNERSHIP, FACETS, NAMES]


class Pages(Audit):
    """One vault with the engine open on it, and the two answers to an audit of its pages."""

    def frame(self, categories: object = None) -> dict:
        frame = super().frame(categories)
        if categories is None or NAMES in categories:
            frame["state"]["search"] = read_engine_search_state.search_frame_state(self.root)
        return frame

    async def save(self, rel: str, text: str) -> None:
        """Save a page whose derivation does not run."""
        writes = [vault.PlannedWrite(path=self.root / self.path(rel), content=text)]
        await asyncio.to_thread(store_media.on_store_thread, self.root, lambda: vault.batch_atomic_write(writes, vault_root=self.root))

    def beside(self, rel: str, text: str | bytes) -> Path:
        """A file that no door writes."""
        path = self.root / self.path(rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Pages(root, engine_client, LAYOUTS[request.param])


def lines(count: int, start: int = 1) -> str:
    return "".join(f"- [finding] Plank {at} is oak. #oak ^plank-{at}\n" for at in range(start, start + count))


def grown(count: int, *front: str, title: str = "Bench", kind: str = "insight") -> str:
    """A compiled page of so many units."""
    return header("\n".join([f"type: {kind}", f"title: {title}", *front]), f"# {title}\n\n## Observations\n\n{lines(count)}")


# --- The size of a page ----------------------------------------------------------------------


def test_a_page_is_asked_at_each_step_exactly_as_python_asks(side):
    counts = [8, 9, 10, 13, 14, 15, 20, 21, 22, 31, 32, 33]

    async def scenario():
        async with serving():
            await side.write({"Notes/Plain.md": grown(8)})
            assert await side.found(COHESION) == []
            # The names stand in another order than the counts, and none is in the order of the alphabet.
            await side.write({f"Notes/{'zyxwvutsrqpo'[at]} plank.md": grown(count, "updated: 2026-02-03") for at, count in enumerate(counts)})
            reply = await side.same({"categories": [COHESION], "detail": "full"})
            asked = {finding["path"][len(side.path("Notes/"))]: finding["meta"] for finding in reply["findings"]}
            assert {name: (meta["units"], meta["step_units"], meta["next_step_units"]) for name, meta in asked.items()} == {
                "y": (9, 9, 14), "x": (10, 9, 14), "w": (13, 9, 14), "v": (14, 14, 21), "u": (15, 14, 21), "t": (20, 14, 21),
                "s": (21, 21, 32), "r": (22, 21, 32), "q": (31, 21, 32), "p": (32, 32, 48), "o": (33, 32, 48)}
            assert all(note_cohesion.QUESTION in finding["detail"] for finding in reply["findings"])
            await side.found(COHESION)

    asyncio.run(scenario())
    assert side.told == {"served": 5}


def test_only_the_pages_that_python_may_ask_about_are_asked(side):
    async def scenario():
        async with serving():
            await side.write({
                "Notes/Zinc.md": grown(9), "Notes/Alder.md": grown(9, "status: active"), "Notes/Unheard.md": grown(9, "status: polished"),
                "Notes/Spelled.md": grown(9, kind="' InSight '"), "Notes/Quoted.md": grown(9, "status: ''"), "Notes/Second/Sources/Kept.md": grown(9),
                # Broad by intent, or only near it.
                "Notes/Hub.md": grown(9, "tags: [oak, hub]"), "Notes/One tag.md": grown(9, "tags: Hub"), "Notes/Marked.md": grown(9, "tags: [' ##SnapShot ']"),
                "Notes/Near.md": grown(9, "tags: [oak, snapshot-testing]"), "Notes/Two words.md": grown(9, "tags: oak, hub"),
                "Notes/Nested.md": grown(9, "tags: [[hub]]"), "Notes/Mapped.md": grown(9, "tags: {hub: 1}"), "Notes/Numbered.md": grown(9, "tags: [1, true, ~, 2026-01-02]"),
                "Notes/Behind.md": grown(9, "tags: ['hub#']"),
                # Pages that lead to others, in any letter case.
                "Notes/index.md": grown(9), "Notes/Second/Index.md": grown(9), "Notes/LOG.MD": grown(9), "Notes/index.md.md": grown(9),
                # Pages of another kind, of another time or in a folder that takes no edit.
                "Notes/Source.md": grown(9, kind="source"), "Notes/Entity.md": grown(9, kind="entity"), "Notes/Unknown.md": grown(9, kind="tasting"),
                "Notes/Untyped.md": header("title: Bench", lines(9)), "Notes/Zero.md": grown(9, kind="0"),
                "Notes/Archived.md": grown(9, "status: archived"), "Notes/Draft.md": grown(9, "status: draft"), "Notes/Dropped.md": grown(9, "status: ' Dropped '"),
                "Notes/Superseded.md": grown(9, "status: superseded"), "Sources/Kept.md": grown(9), "Evidence/Kept.md": grown(9),
            })
            assert await side.found(COHESION) == [
                "Notes/Alder.md", "Notes/Behind.md", "Notes/Mapped.md", "Notes/Near.md", "Notes/Nested.md", "Notes/Numbered.md", "Notes/Quoted.md",
                "Notes/Second/Sources/Kept.md", "Notes/Spelled.md", "Notes/Two words.md", "Notes/Unheard.md", "Notes/Zinc.md", "Notes/index.md.md"]

    asyncio.run(scenario())
    assert side.told == {"served": 2}


def test_a_page_is_due_from_the_date_that_python_reads(side):
    dates = {
        "Updated": "updated: 2026-02-03\ncreated: 2026-01-01", "Created": "created: 2026-01-01", "None": "size: 3", "Empty": "updated: ''\ncreated: 2026-01-01",
        "Null": "updated:\ncreated: 2026-01-01", "Zero": "updated: 0\ncreated: 2026-01-01", "Odd": "updated: soon\ncreated: 2026-01-01",
        "Number": "updated: 7\ncreated: 2026-01-01", "List": "updated: [2026-01-05]\ncreated: 2026-01-01", "West": "updated: 2026-02-03T23:30:00-01:00",
        "Quoted": "updated: '2026-02-03 00:30:00+01:00'", "Basic": "created: '20260203'",
    }

    async def scenario():
        async with serving():
            await side.write({f"Notes/{name}.md": grown(9, front) for name, front in dates.items()})
            reply = await side.same({"categories": [COHESION]})
            due = {Path(finding["path"]).stem: finding["meta"]["due_since"] for finding in reply["findings"]}
            today = datetime.date.today().isoformat()
            assert due == {
                "Updated": "2026-02-03", "Created": "2026-01-01", "None": today, "Empty": "2026-01-01", "Null": "2026-01-01", "Zero": "2026-01-01",
                "Odd": today, "Number": today, "List": today, "West": "2026-02-04", "Quoted": "2026-02-02", "Basic": "2026-02-03"}
            await side.write({"Notes/Odd.md": grown(9, "updated: '2026-02-03x10:00'")})
            await side.refused({"categories": [COHESION]}, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 1, "page_unported": 1}


#: Text that a count of lines takes for units and the parser does not, or the reverse, each beside eight units.
SHAPES = {
    "Fence": "```\n- [finding] Inside a fence.\n```\n", "Open fence": "~~~ text\n- [finding] Inside a fence.\n",
    "Comment": "<!-- - [finding] Inside a comment. -->\n", "Long comment": "<!--\n- [finding] Inside a comment.\n-->\n",
    "Table": "| tool | wood |\n|---|---|\n| - [finding] saw | oak |\n", "Indented": "- Tools\n    - [finding] Below an item.\n",
    "Two spaces": "- Tools\n  - [finding] Below an item.\n", "Task": "- [ ] Plane the oak.\n- [x] Saw the oak.\n",
    "Quote": "> - [finding] In a quote.\n", "Star": "* [finding] With a star.\n", "Plus": "+ [finding] With a plus.\n",
    "Ordered": "1. [finding] With a number.\n", "Several": "- [finding, decision] Two categories.\n", "Unknown word": "- [whim] A category of no registry.\n",
    "Wrapped": "- [finding] Over\n  two lines.\n", "Rich": "## Decision\n\nThe oak stays.\n", "Rich list": "## Decision\n\n- [finding] In a unit of its own.\n",
    "Bare rich": "## Decision\n\n", "Twice": "- [finding] Plank 1 is oak. #oak\n- [finding] Plank 1 is oak. #oak\n", "Link": "- [finding](https://example.org/a) A link.\n",
    "Emoji": "- [finding] 🪵 The caf\u00e9 bench, cafe\u0301 too.\n", "Empty": "- [finding]\n",
}


def test_the_units_are_those_that_python_s_index_selects(side):
    async def scenario():
        async with serving():
            await side.write({f"Notes/{name}.md": grown(8) + "\n" + text for name, text in SHAPES.items()})
            await side.write({
                "Notes/Windows.md": grown(9).replace("\n", "\r\n"), "Notes/Mark.md": "\ufeff" + grown(9), "Notes/No end.md": grown(9).rstrip("\n"),
                "Notes/Empty page.md": "", "Notes/Only header.md": "---\ntype: insight\n---", "Notes/Bytes.md": b"\xff" + grown(9).encode(),
                "Notes/LOUD.MD": grown(9), "Notes/Twice.md.md": grown(9), "Notes/Caf\u00e9/Bench.md": grown(9), "Notes/Cafe\u0301s/Bench.md": grown(9),
                "Notes/zinc.md": grown(9), "Notes/Zinc two.md": grown(9), "Notes/Mac.md": grown(9).replace("\n", "\r"),
            })
            found = await side.found(COHESION)
            names = {name.removeprefix("Notes/").removesuffix(".md") for name in found}
            assert {"Star", "Plus", "Several", "Unknown word", "Rich", "Rich list", "Twice", "Emoji"} <= names
            assert not {"Fence", "Open fence", "Table", "Task", "Quote", "Ordered", "Bare rich", "Bytes", "Empty page", "Only header"} & names
            assert {"Windows", "Mark", "No end", "LOUD.MD", "Twice.md", "Caf\u00e9/Bench", "Cafe\u0301s/Bench", "zinc", "Zinc two"} <= names

    asyncio.run(scenario())
    assert side.told == {"served": 2}


def test_a_page_whose_units_only_python_reads_leaves_the_audit_to_python(side, monkeypatch):
    layer = Path(ownership.layer_folders()[0]).name
    odd = {
        "list below an empty line": header("type: insight\ntags:\n\n  - a\n b", lines(9)), "no colon": header("type: insight\njust words", lines(9)),
        "anchor": header("type: insight\na: &x 1\nb: *x", lines(9)), "a status that is a number": grown(9, "status: 7"),
        "a list for a status": grown(9, "status: [archived]"), "member": grown(9, "container_member: x"),
        "a line that Python ends at a separator": grown(9) + "- [finding] One\u2028- [finding] Two\n",
    }
    asked = {"categories": [COHESION]}

    async def scenario():
        async with serving():
            await side.write({"Notes/Zinc.md": grown(9), "Notes/Listed.md": grown(9, "tags:\n\n  - oak\n\n  - ash")})
            assert await side.found(COHESION) == ["Notes/Listed.md", "Notes/Zinc.md"]
            for text in odd.values():
                await side.write({"Notes/Odd.md": text})
                await side.refused(asked, "page_unported")
            await side.write({"Notes/Odd.md": grown(3)})

            # A file that the store does not hold: Python reads its units from the text.
            for rel in ("Notes/.dot.md", f"{layer}/Loose.md"):
                stray = side.beside(rel, grown(9))
                await side.refused(asked, "derivation_behind")
                # One that nobody is asked about has no say.
                stray.write_text(grown(9, "status: archived"))
                await side.same(asked)
                stray.unlink()
            side.beside("Notes/.bytes.md", b"\xff" + grown(9).encode())
            await side.same(asked)

            # A page that was saved and waits for its index.
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
            await side.save("Notes/Late.md", grown(9))
            assert underived(side.root, side.path("Notes/Late.md"))
            await side.refused(asked, "derivation_behind")

    asyncio.run(scenario())
    assert side.told == {"served": 5, "page_unported": len(odd), "derivation_behind": 3}


def many_receipts(side: Pages) -> Path:
    """The folder of the receipts, with so many files that its listing can be met."""
    receipts = source_corrections.receipt_root(side.root)
    receipts.mkdir(parents=True, exist_ok=True)
    for at in range(20_000):
        (receipts / f"note {at}.txt").touch()
    return receipts


def touch(folder: Path) -> None:
    """Change the folder, so that the engine lists it again."""
    (folder / "note 0.txt").rename(folder / "note.txt")
    (folder / "note.txt").rename(folder / "note 0.txt")


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_walk_leaves_the_audit_to_python(side, engine, rule):  # noqa: F811
    """As in `test_audit_dates_parity`: the engine is stopped where it lists the receipts, and the rule comes then."""
    async def scenario():
        async with serving():
            await side.write({"Notes/Zinc.md": grown(9)})
            receipts = many_receipts(side)
            rules = access.access_config_path(side.root) if rule == "access" else policy.governance_root(side.root) / "rules" / "notes.yaml"
            asked = {"categories": [COHESION]}
            await side.same(asked)
            for _ in range(20):
                touch(receipts)
                frame = await asyncio.to_thread(side.frame, asked["categories"])
                with held_at(receipts, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", asked, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("readonly:\n  - Notes/\n")
                served = await asking
                if during:
                    break
            assert during and (served.status, served.reason) == ("not_served", "governance"), served

    asyncio.run(scenario())
    assert side.told == {"served": 1}


# --- The place of a page ---------------------------------------------------------------------


IDS = [f"00000000-0000-4000-8000-{at:012d}" for at in range(20)]
FIRST_DAY = datetime.date(2026, 2, 3)


def placed(title: str, *front: str) -> str:
    return header("\n".join(["type: insight", f"title: {title}", *front]), f"# {title}\n\nOak.\n")


def ask(side: Pages, *keys: str, on: datetime.date = FIRST_DAY) -> None:
    """Record pages as asked. A key that ends as a page's path does is one below the managed root."""
    ownership_rotation.mark_asked(side.root, [side.path(key) if key.lower().endswith(".md") else key for key in keys], on=on)


def test_the_pages_that_were_asked_are_found_exactly_as_python_finds_them(side):
    async def scenario():
        async with serving():
            pages = {
                "Notes/Zinc.md": placed("Zinc bench", "project: workshop"), "Notes/Alder/Bench.md": placed("Alder", "projects: [garden]"),
                "Notes/Named.md": placed("Named", "project: workshop", f"exomem_id: {IDS[1]}"), "Notes/Upper.md": placed("Upper", "project: workshop", f"exomem_id: '{{{IDS[2].upper()}}}'"),
                "Notes/New key.md": placed("New key", "project: workshop", f"evermatter_id: {IDS[3]}"),
                "Notes/Same twice.md": placed("Same", "project: garden", "projects: [garden, ' garden ']"), "Notes/Nested.md": placed("Nested", "project: [[garden]]"),
                "Notes/Number.md": placed("Number", "project: 7"), "Notes/Never asked.md": placed("Never", "project: workshop"),
                # These name no home or several, or take no question.
                "Notes/No project.md": placed("None"), "Notes/Two homes.md": placed("Two", "projects: [garden, workshop]"),
                "Notes/Home and list.md": placed("Home", "project: garden", "projects: [workshop]"), "Notes/Yes.md": placed("Yes", "project: yes"),
                "Notes/Zero.md": placed("Zero", "project: 0"), "Notes/Empty.md": placed("Empty", "project: ' '"), "Notes/Mapped.md": placed("Mapped", "project: {garden: 1}"),
                "Notes/Hub.md": placed("Hub", "project: garden", "tags: [hub]"), "Notes/index.md": placed("Index", "project: garden"),
                "Notes/Old.md": placed("Old", "project: garden", "status: superseded"), "Sources/Kept.md": placed("Kept", "project: garden"),
                "Notes/Source.md": placed("Source", "project: garden").replace("insight", "source"),
                "Notes/Bad id.md": placed("Bad id", "project: garden", "exomem_id: oak"), "Notes/Two ids.md": placed("Two ids", "project: garden", f"exomem_id: {IDS[4]}", f"evermatter_id: {IDS[5]}"),
                "Bare.md": placed("Bare", "project: garden"),
                "Notes/Heading.md": header("type: insight\nproject: garden", "# \U0001fab5 caf\u00e9 bench\n\nOak.\n"),
                "Notes/Stem only_name.md": header("type: insight\nproject: garden", "Oak.\n"),
            }
            await side.write(pages)
            # Nobody was asked, and the ledger is not there.
            assert not ownership_rotation.asked_path(side.root).exists()
            assert await side.found(OWNERSHIP) == []
            ask(side, "Notes/Never written.md")
            assert await side.found(OWNERSHIP) == []
            ask(side, *(rel for rel in pages if rel != "Notes/Never asked.md"), on=FIRST_DAY)
            # The id tells a page that has one, and its path does not.
            found = await side.found(OWNERSHIP)
            by_path = ["Bare.md", "Notes/Alder/Bench.md", "Notes/Bad id.md", "Notes/Heading.md", "Notes/Nested.md", "Notes/Number.md",
                       "Notes/Same twice.md", "Notes/Stem only_name.md", "Notes/Two ids.md", "Notes/Zinc.md"]
            assert found == by_path
            ask(side, IDS[1], IDS[2], IDS[3], IDS[4], on=datetime.date(2026, 2, 4))
            # A second day for the same page changes nothing.
            with ownership_rotation.asked_path(side.root).open("a") as ledger:
                ledger.write(json.dumps({"key": IDS[1], "on": "2026-02-09"}) + "\n")
            reply = await side.same({"categories": [OWNERSHIP]})
            rows = {finding["path"].removeprefix(side.managed): finding for finding in reply["findings"]}
            assert sorted(rows) == sorted([*by_path, "Notes/Named.md", "Notes/New key.md", "Notes/Upper.md"])
            assert rows["Notes/Named.md"]["meta"]["due_since"] == "2026-02-04" and rows["Notes/Zinc.md"]["meta"]["due_since"] == "2026-02-03"
            assert rows["Notes/Alder/Bench.md"]["meta"]["home_folder"] == side.path("Notes/Alder") and rows["Notes/Nested.md"]["meta"]["project"] == "garden"
            assert ownership_review.keep_call() in rows["Notes/Zinc.md"]["detail"]
            await side.found(OWNERSHIP)

            # A page keeps its question where it goes, and another title makes another version.
            await side.write({"Notes/Named.md": placed("Renamed", "project: workshop", f"exomem_id: {IDS[1]}")})
            again = await side.same({"categories": [OWNERSHIP]})
            [renamed] = [finding for finding in again["findings"] if finding["path"].endswith("Notes/Named.md")]
            assert renamed["meta"]["signal_version"] != rows["Notes/Named.md"]["meta"]["signal_version"]

    asyncio.run(scenario())
    assert side.told == {"served": 10}


def test_the_ledger_is_read_as_python_reads_it(side):
    asked = {"categories": [OWNERSHIP]}

    def row(rel: str, on: str = "2026-02-03") -> bytes:
        return json.dumps({"key": side.path(rel), "on": on}, ensure_ascii=False).encode() + b"\n"

    async def scenario():
        async with serving():
            await side.write({f"Notes/{name}.md": placed(name, "project: garden") for name in ("Zinc", "Alder", "Caf\u00e9", "Oak")})
            ledger = ownership_rotation.asked_path(side.root)
            ledger.parent.mkdir(parents=True, exist_ok=True)
            ledger.write_bytes(b"")
            assert await side.found(OWNERSHIP) == []
            # Faulty lines are passed over, and a line without an end waits for it.
            faulty = (b"not json\n", b"\n", b"[]\n", b"7\r\n", b'{"key":"a"}\n', b'{"on":"2026-02-03"}\n', b'{"key":"a","on":"soon"}\n', b'{"key":"a","on":3}\n',
                      b"\xc3(\n", row("Notes/Oak.md", "2026-02-30"), b'{"key": {"a": [1, 2.50]}, "on": null}\n')
            with ledger.open("ab") as out:
                out.write(b"".join(faulty) + row("Notes/Zinc.md") + row("Notes/Caf\u00e9.md", "20260204").replace(b"\n", b"\r") + row("Notes/Alder.md")[:-4])
            assert await side.found(OWNERSHIP) == ["Notes/Zinc.md"]
            with ledger.open("ab") as out:
                out.write(row("Notes/Alder.md")[-4:] + row("Notes/Zinc.md", "2026-02-20"))
            reply = await side.same(asked)
            assert [(Path(finding["path"]).stem, finding["meta"]["due_since"]) for finding in reply["findings"]] == [
                ("Alder", "2026-02-03"), ("Caf\u00e9", "2026-02-04"), ("Zinc", "2026-02-03")]

            # The same file, shorter: Python reads it again.
            ledger.write_bytes(row("Notes/Oak.md"))
            assert await side.found(OWNERSHIP) == ["Notes/Oak.md"]
            # The same file with other lines and no fewer bytes: Python keeps what it read.
            ledger.write_bytes(row("Notes/Zinc.md") + row("Notes/Alder.md"))
            python = json.loads(side.python(asked))
            assert {Path(finding["path"]).stem for finding in python["findings"]} != {"Zinc", "Alder"}
            await side.refused(asked, "page_unported")
            # Another file in its place is read from its start.
            ledger.with_name("next").write_bytes(row("Notes/Zinc.md") + row("Notes/Alder.md"))
            ledger.with_name("next").replace(ledger)
            assert await side.found(OWNERSHIP) == ["Notes/Alder.md", "Notes/Zinc.md"]

            # What Python's reader takes and this one does not.
            before = ledger.read_bytes()
            for odd in (b'{"key":7,"on":"2026-02-03"}\n', b'{"key":"a","on":"2026-02-03","x":NaN}\n', b'{"key":"\\ud800","on":"2026-02-03"}\n', b"\xef\xbb\xbf{}\n"):
                ledger.with_name("next").write_bytes(before + odd)
                ledger.with_name("next").replace(ledger)
                await side.refused(asked, "page_unported")
            ledger.with_name("elsewhere").write_bytes(before)
            ledger.unlink()
            ledger.symlink_to(ledger.with_name("elsewhere"))
            await side.refused(asked, "page_unported")
            ledger.unlink()
            assert await side.found(OWNERSHIP) == []

    asyncio.run(scenario())
    assert side.told == {"served": 11, "page_unported": 6}


def test_an_asked_page_that_only_the_disk_has_leaves_the_audit_to_python(side):
    asked = {"categories": [OWNERSHIP]}

    async def scenario():
        async with serving():
            await side.write({"Notes/Zinc.md": placed("Zinc", "project: garden")})
            side.beside("Notes/.dot.md", placed("Dot", "project: garden"))
            ask(side, "Notes/Zinc.md")
            assert await side.found(OWNERSHIP) == ["Notes/Zinc.md"]
            ask(side, "Notes/.dot.md")
            await side.refused(asked, "page_unported")
            side.beside("Notes/.dot.md", placed("Dot"))
            await side.same(asked)
            for text in (placed("Odd", "project: garden", "status: 7"), placed("Odd", "project: 2026-02-03T10:00:00"), placed("Odd", "project: garden", "a: &x 1")):
                await side.write({"Notes/Zinc.md": text})
                await side.refused(asked, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 3, "page_unported": 4}


# --- The facets of an entity -----------------------------------------------------------------


def entity(body: str, *front: str) -> str:
    return header("\n".join(["type: entity", "entity_type: concept", "title: Oak", *front]), body)


#: The items of one facet, each with whether Python finds it.
ITEMS = {
    "- Oak is hard.": True, "* Ash bends.": True, "+ Elm resists water.": True, "   - Three spaces.": True, "-\tA tab.": True,
    "- It's a \"quote\".": True, "- It's here.": True, "- A back\\slash `and` code.": True, "- Caf\u00e9, cafe\u0301, \u5bb6 and \U0001fab5.": True,
    "- A zero\u200bwidth and a no\u00a0break.": True, "- See [[Bench]] for more.": False, "- There is more in [[Bench]] today.": True, "- [[Bench|the bench]] and `[[Ash]]`": True,
    "- [Bench](Bench.md)": True, "- [unknown word] A label of no registry.": False, "- [decision] Oak it is. ^oak-1": False,
    "- [[Bench]]": False, "- [[Bench]], [[Ash]]!": False, "- `[[Ash]]`": True, "- ...": False, "- 7": True, "- \u2167": True,
    "- [ ] Buy oak.": False, "- [x] Bought.": False, "- [-] Dropped.": False, "- [  ] Two spaces.": False, "- []": False, "- [x]Bought.": False,
    "- colour:: brown": False, "- std::oak": False, "- related_to [[Bench]]": False, "- made_of: [[Bench]]": False, "- Over\n  two lines.": False,
    "- Over\nlazy lines.": False, "- One\n\n  Two paragraphs.": True, "- Parent\n  - child": True, "- - double": False, "- # Heading": False,
    "- > quote": False, "- ```\n  fence\n  ```": False, "-": False, "-\n  later": False, "- <!-- hidden -->": False, "1. Numbered.": False,
    "> - Quoted.": False, "    - In code.": False, "```\n- In a fence.\n```": False, "<div>\n- In markup.\n</div>": False, "<!--\n- In a comment.\n-->": False,
    "| a |\n|---|\n| - b |": False, "- A line\x0bbreak.": False, "- Ends with spaces.   ": True, "- **Bold** and *more*": True, "\\- Escaped.": False,
}
HEADINGS = {
    "## Traits": True, "## Open questions": False, "## Soft spots": True, "## Traits & *woods*:": True, "## It's \"old\" \\ caf\u00e9 \U0001fab5": True, "##   Spaced   ##": True, "## \uff34raits": True,
    "## Observations": False, "## OBSERVATIONS:": False, "## Observations!": True, "## 2026": False, "## \U0001fab5": False, "##": False, "# Top": False,
    "### Deeper": False, "Traits\n---": False, "## Relations": False, "## " + "long " * 14: False, "## Decision": False, "> ## Quoted": False,
}


def test_the_claims_in_the_facets_are_those_that_python_finds(side):
    async def scenario():
        async with serving():
            await side.write({"Entities/Concepts/Plain.md": entity("# Oak\n\n## Observations\n\n- Oak is hard.\n"), "Notes/Zinc.md": grown(3)})
            assert await side.found(FACETS) == []
            items = {f"Entities/Concepts/{at:02} item.md": entity(f"# Oak\n\n## Traits\n\n{text}\n") for at, text in enumerate(ITEMS)}
            headings = {f"Entities/Concepts/{at:02} heading.md": entity(f"# Oak\n\n{text}\n\n- Oak is hard.\n") for at, text in enumerate(HEADINGS)}
            await side.write(items | headings)
            reply = await side.same({"categories": [FACETS], "detail": "full"})
            found = {finding["path"].removeprefix(side.managed) for finding in reply["findings"]}
            for pages, expected in ((items, ITEMS), (headings, HEADINGS)):
                python = dict(zip(expected, (rel in found for rel in pages), strict=True))
                assert python == expected
            await side.found(FACETS)

    asyncio.run(scenario())
    assert side.told == {"served": 5}


def test_a_page_of_facets_is_read_as_a_whole(side):
    body = (
        "Lead.\n\n- Before a heading.\n\n## Traits\n\n- Oak is hard.\n- [finding] Oak floats. #oak ^oak-2\n- Oak is hard.\n\n"
        "## Decision\n\nWe use oak.\n\n- An item in a rich unit.\n\n## Uses\n\n- [[Bench]]\n- A bench.\n\n"
        "## Relations\n\n- related_to [[Ash]]\n- A word in the wrong place.\n\n## Uses\n\n- A \u2028separator\n- After it.\n"
    )

    async def scenario():
        async with serving():
            await side.write({
                "Entities/Concepts/Oak.md": entity(body), "Entities/Concepts/Ash.md": entity(body, "status: archived"), "Entities/index.md": entity(body),
                "Notes/Elsewhere.md": entity(body), "Entities/Concepts/Windows.md": entity(body).replace("\n", "\r\n"),
                "Entities/Concepts/Mark.md": "\ufeff" + entity(body), "Entities/Concepts/No end.md": entity(body).rstrip("\n"),
                "Entities/Concepts/Loud.MD": entity(body), "Entities/Concepts/Caf\u00e9.md": entity(body), "Entities/Concepts/Cafe\u0301s.md": entity(body),
                # Pages of another type have no facets.
                "Entities/Concepts/Note.md": entity(body).replace("type: entity\n", "type: insight\n", 1), "Entities/Concepts/Bare.md": body,
                "Entities/Concepts/Empty.md": "", "Entities/Concepts/Header.md": "---\ntype: entity\n---", "Entities/Concepts/Bytes.md": b"\xff" + entity(body).encode(),
            })
            found = await side.found(FACETS)
            assert {name.rpartition("/")[2] for name in found} == {
                "Oak.md", "Ash.md", "index.md", "Elsewhere.md", "Windows.md", "Mark.md", "No end.md", "Loud.MD", "Caf\u00e9.md", "Cafe\u0301s.md"}
            assert found.count("Entities/Concepts/Oak.md") == 4
            asked = {"categories": [FACETS]}
            # Python reads the line ends of an old machine in the text and not in the units.
            await side.write({"Entities/Concepts/Mac.md": entity(body).replace("\n", "\r")})
            await side.refused(asked, "page_unported")
            await side.write({"Entities/Concepts/Mac.md": "Oak.\n"})
            stray = side.beside("Entities/.dot.md", entity(body))
            await side.refused(asked, "derivation_behind")
            stray.write_text(body)
            await side.same(asked)

    asyncio.run(scenario())
    assert side.told == {"served": 3, "page_unported": 1, "derivation_behind": 1}


# --- The name of a page ----------------------------------------------------------------------


@pytest.fixture
def clock(monkeypatch):
    """Both sides look at one clock, which stands still."""
    class Still(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 3, 4, 5, 6, 7, tzinfo=tz)

    still = types.SimpleNamespace(**{**vars(datetime), "datetime": Still})
    monkeypatch.setattr(name_drift, "dt", still)
    monkeypatch.setattr(read_engine_audit_pages_state, "dt", still)


async def drifted(side: Pages) -> dict | None:
    """The one finding of a vault, after both details gave Python's reply, with a record for each page that it counts."""
    reply = await side.same({"categories": [NAMES], "detail": "full"})
    await side.same({"categories": [NAMES]})
    served = await asyncio.to_thread(side.ask, {"categories": [NAMES]})
    listed = await asyncio.to_thread(name_drift.listing, side.root, limit=200)
    named = Counter(Path(record["path"]).name for record in served.records)
    assert named >= Counter(row["current_name"] for row in listed["pages"])
    counted = listed["total_drifted"] + listed["no_usable_title"] + listed["refused"]
    if not reply["findings"]:
        return None
    [finding] = reply["findings"]
    assert len(served.records) >= counted + 1
    return finding


def test_the_names_that_drift_are_one_finding_as_python_writes_it(side, clock):
    async def scenario():
        async with serving():
            await put(side.root, {side.path("Notes/Tools/marks.md"): page("???"), side.path("Notes/Tools/crane rota.md"): page("Crane Rota")})
            assert await drifted(side) is None
            await put(side.root, {side.path("Notes/Tools/plane.md"): page("Jack plane")})
            one = await drifted(side)
            assert (one["path"], one["meta"]["drifted"], one["meta"]["untitled"], one["meta"]["scanned_at"]) == (
                side.path("index.md"), 1, 1, "2026-03-04 05:06 UTC")
            assert "of up to 1 to the user" in one["detail"] and one["meta"]["review_ref"] in one["meta"]["call"]
            await put(side.root, shapes(side.root))
            many = await drifted(side)
            assert many["meta"]["drifted"] > 30 and many["meta"]["untitled"] >= 4
            assert many["meta"]["signal_version"] != one["meta"]["signal_version"]

    asyncio.run(scenario())
    assert side.told == {"served": 6}


def test_more_pages_than_one_batch_are_offered_a_batch(side, clock, monkeypatch):
    async def scenario():
        async with serving():
            await put(side.root, {side.path(f"Notes/Tools/{at}.md"): page(f"Plane {at}") for at in range(4)})
            for batch, offered in ((3, 3), (4, 4), (5, 4)):
                monkeypatch.setattr(name_drift, "BATCH_PAGES", batch)
                finding = await drifted(side)
                assert finding["meta"]["batch_pages"] == batch and f"of up to {offered} to the user" in finding["detail"]

    asyncio.run(scenario())
    assert side.told == {"served": 6}


def test_a_remembered_refusal_counts_until_a_page_changes(side, clock):
    asked = {"categories": [NAMES]}
    first, second, linking, returns, marked = (side.path(f"Notes/Tools/{name}.md") for name in ("a-saw", "b-saw", "Rack", "c-saw", "d-saw"))
    pages = {
        first: page("Saw: fine"), second: page("Saw | fine"), linking: page("Rack", body="\n[[a-saw]]\n"),
        returns: page("Written elsewhere").replace("\n", "\r\n"), marked: "\ufeff" + page("With a mark"),
    }

    def digest(rel: str) -> str:
        return hashlib.sha256((side.root / rel).read_bytes()).hexdigest()

    def remember(entries: dict[str, dict], reader: str | None = None) -> None:
        file = name_drift._refusals_path(side.root)  # noqa: SLF001
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"version": 1, "readers": {reader or relocate.reader_key(side.root): entries}}), encoding="utf-8")

    async def scenario():
        async with serving():
            await put(side.root, pages)
            plain = await drifted(side)
            assert plain["meta"]["drifted"] == 4
            entry = {"code": "SEMANTIC_MINIMUM", "hash": digest(first), "referrers": {linking: digest(linking)}}
            remember({first: entry})
            held = await drifted(side)
            assert (held["meta"]["drifted"], held["meta"]["refused_codes"]) == (3, {"SEMANTIC_MINIMUM": 1})
            served = await asyncio.to_thread(side.ask, asked)
            assert linking in {record["path"] for record in served.records}

            # The hash is over the bytes of the file, with its line ends and its mark.
            others = {path: {"code": code, "hash": digest(path), "referrers": {}} for path, code in ((returns, "Z_LAST"), (marked, "A_FIRST"))}
            remember({first: entry, **others})
            held = await drifted(side)
            assert list(held["meta"]["refused_codes"].items()) == [("A_FIRST", 1), ("SEMANTIC_MINIMUM", 1), ("Z_LAST", 1)]
            remember({path: {**entry, "hash": digest(path), "referrers": {}} for path in (first, second, returns, marked)})
            assert await drifted(side) is None

            for entries, reader in (
                ({first: entry}, "somebody"), ({first: {**entry, "hash": "0" * 64}}, None),
                ({first: {**entry, "referrers": {side.path("Notes/Tools/Gone.md"): "0" * 64}}}, None), ({first: {**entry, "hash": None}}, None),
            ):
                remember(entries, reader)
                assert (await drifted(side))["meta"]["refused"] == 0
            remember({first: {**entry, "code": 7}})
            await side.refused(asked, "page_unported")
            name_drift._refusals_path(side.root).write_text("{")  # noqa: SLF001
            assert (await drifted(side))["meta"]["refused"] == 0

            # The file changes between the worker's frame and the end of the call.
            remember({first: entry})
            frame = await asyncio.to_thread(side.frame, [NAMES])
            remember({first: entry, **others})
            served = await asyncio.to_thread(lambda: side.engine.request("audit", asked, **frame))
            assert (served.status, served.reason) == ("not_served", "page_unported")
            await put(side.root, {linking: page("Rack", body="\n[[a-saw]] once more\n")})
            remember({first: entry})
            assert (await drifted(side))["meta"]["refused"] == 0

    asyncio.run(scenario())
    assert side.told == {"served": 20, "page_unported": 1}


def test_a_name_that_only_python_plans_leaves_the_audit_to_python(side, clock, monkeypatch):
    odd = side.path("Notes/Tools/odd.md")
    texts = {
        "a date": page(None, more="title: 2026-07-08\n"), "a number": page(None, more="title: 12\n"), "an anchor": page("Saw", more="other: &a x\n"),
        "an alias": page("Saw", more="a: &a x\nb: *a\n"), "no colon": page("Saw", more="tags\n"),
    }

    async def scenario():
        async with serving():
            await put(side.root, {side.path("Notes/Tools/plane.md"): page("Jack plane"), side.path("Notes/Tools/Caf\u00e9.md"): page("Cafe\u0301")})
            assert (await drifted(side))["meta"]["drifted"] == 1
            asked = {"categories": [NAMES]}
            for text in texts.values():
                await put(side.root, {odd: text})
                await side.refused(asked, "page_unported")
            await put(side.root, {odd: page("Hand\u200bsaw")})
            await side.refused(asked, "name_unresolved")
            await put(side.root, {odd: page("Saw", more="tags:\n\n- brass\n- oak\n")})
            assert (await drifted(side))["meta"]["drifted"] == 2

            # A page beside the store that a rename would name, one that none names, and one that holds a name.
            stray = side.beside("Notes/Tools/.kept/a.md", page("Loose"))
            await side.refused(asked, "page_unported")
            stray.write_text("---\ntype: chart\ntitle: Loose\n---\n")
            await side.same(asked)
            stray.write_text("---\ntype: chart\ntitle: Jack Plane\n---\n")
            await side.refused(asked, "name_unresolved")
            stray.unlink()
            aside = side.root.parent / "aside.md"
            aside.write_text("# Aside\n")
            stray.hardlink_to(aside)
            await side.refused(asked, "vault_layout")
            stray.unlink()
            await side.same(asked)

            # A worker that sends no plan, or no state of a search.
            for part in ("search", "names"):
                frame = await asyncio.to_thread(side.frame, [NAMES])
                if part == "search":
                    del frame["state"]["search"]
                else:
                    frame["state"]["audit"]["pages"]["names"] = None
                served = await asyncio.to_thread(lambda sent=frame: side.engine.request("audit", asked, **sent))
                assert (served.status, served.reason) == ("not_served", "args_unported"), part

            # A page that was saved and waits for its index.
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: 0)
            await side.save("Notes/Tools/late.md", page("Later"))
            served = await asyncio.to_thread(side.ask, asked)
            assert (served.status, served.reason) in {("not_served", "derivation_behind"), ("not_served", "pending_writes")}

    asyncio.run(scenario())
    assert side.told == {"served": 6, "page_unported": 6, "name_unresolved": 2, "vault_layout": 1}


def test_a_vault_without_its_top_index_has_no_such_finding(side, clock):
    asked = {"categories": [NAMES]}

    async def scenario():
        async with serving():
            await put(side.root, {side.path("Notes/Tools/plane.md"): page("Jack plane")})
            assert await drifted(side) is not None
            before = await asyncio.to_thread(side.frame, [NAMES])
            await asyncio.to_thread(
                store_media.on_store_thread, side.root,
                lambda: commands.op_delete(side.root, path=side.path("index.md"), confirm=True, allow_curated=True, force_orphan=True, force_superseded=True))
            assert (await side.same(asked))["findings"] == []
            # A worker that still knows the page.
            frame = await asyncio.to_thread(side.frame, [NAMES])
            frame["state"]["audit"]["pages"]["names"]["drift"]["item"] = before["state"]["audit"]["pages"]["names"]["drift"]["item"]
            served = await asyncio.to_thread(lambda: side.engine.request("audit", asked, **frame))
            assert (served.status, served.reason) == ("not_served", "vault_layout")

    asyncio.run(scenario())
    assert side.told == {"served": 3}


# --- The four together -----------------------------------------------------------------------


def test_the_four_stand_in_python_s_order_alone_together_and_beside_others(side, clock):
    async def scenario():
        async with serving():
            await side.write({
                "Notes/Zinc.md": grown(14, "project: garden", "updated: 2026-02-03", title="A renamed bench"),
                "Entities/Concepts/Oak.md": entity("# Oak\n\n## Traits\n\n- Oak is hard.\n"),
                "Notes/Trial.md": header("type: experiment\ntitle: Trial\nstatus: running\nupdated: " + ago(400), "Oak.\n"),
            })
            ask(side, "Notes/Zinc.md")
            for detail in ("full", "actionable"):
                for chosen in (*([one] for one in FOUR), FOUR, FOUR[::-1], [NAMES, "missing_sources", COHESION], ["unfinished_experiments", FACETS], [OWNERSHIP, OWNERSHIP]):
                    for limit in (None, 0, 1):
                        args = {"categories": chosen, "detail": detail} | ({} if limit is None else {"legacy_sample_limit": limit})
                        reply = await side.same(args)
                        if chosen in (FOUR, FOUR[::-1]) and detail == "full":
                            assert [finding["category"] for finding in reply["findings"]] == [FACETS, COHESION, OWNERSHIP, NAMES]
            side.seconds = 30
            await side.same({"categories": FOUR})

    asyncio.run(scenario())
    assert side.told == {"served": 55}


TYPES = """schema_version: 1
entries:
  gadget:
    label: Gadget
    parent: insight
    attributes: {folder: Gadgets}
"""
STATUSES = """schema_version: 1
entries:
  whirling:
    label: Whirling
    aliases: [Spinning top]
    status: active
    attributes: {class: live}
  shelved:
    label: Shelved
    status: active
    attributes: {class: retired}
"""


def test_the_vault_s_own_words_are_read_as_python_reads_them(side, clock):
    chosen = [COHESION, OWNERSHIP]

    async def scenario():
        async with serving():
            pages = {f"Notes/{name}.md": grown(9, "project: garden", *front, kind=kind) for name, kind, front in (
                ("Zinc", "gadget", []), ("Alder", "gadgets", []), ("Cog", "GADGET", ["status: spinning_TOP"]), ("Bit", "gadget", ["status: shelved"]),
                ("Awl", "insight", ["status: shelved"]))}
            await side.write(pages)
            ask(side, *pages)
            await side.same({"categories": chosen})
            before = await asyncio.to_thread(side.frame, FOUR)
            await side.write({"_Schema/note-types.yaml": TYPES, "_Schema/statuses.yaml": STATUSES})
            for category in chosen:
                found = await side.found(category)
                assert {"Notes/Zinc.md", "Notes/Cog.md"} <= set(found) and "Notes/Bit.md" not in found and "Notes/Awl.md" not in found
            served = await asyncio.to_thread(side.ask, {"categories": [COHESION]})
            assert side.path("_Schema/note-types.yaml") in {record["path"] for record in served.records}
            await side.same({"categories": FOUR})
            # A state of another moment than the store's.
            stale = lambda state: {**state, "audit": {**state["audit"], "pages": before["state"]["audit"]["pages"]}}  # noqa: E731
            for category in (COHESION, OWNERSHIP, FACETS):
                await side.refused({"categories": [category]}, "registry_skew", state=stale)
            await side.write({"_Schema/statuses.yaml": "schema_version: 7\n"})
            # Python answers with an error of its own.
            served = await asyncio.to_thread(side.ask, {"categories": [COHESION]})
            assert (served.status, served.reason) == ("not_served", "registry_skew")

    asyncio.run(scenario())
    assert side.told == {"served": 6, "registry_skew": 3}


def test_the_drawn_requests_are_answered(side, clock):
    async def scenario():
        async with serving():
            await side.write({
                "Notes/Zinc.md": grown(14, "project: garden", title="A renamed bench"),
                "Entities/Concepts/Oak.md": entity("# Oak\n\n## Traits\n\n" + "".join(f"- Oak is hard, {at}.\n" for at in range(7))),
            })
            ask(side, "Notes/Zinc.md")
            store = connection.store_path(side.root)
            kind = KINDS["audit_pages"]
            drawn = list(kind.draw(random.Random(3), side.root, store))
            assert drawn == list(kind.draw(random.Random(3), side.root, store))
            assert drawn != list(kind.draw(random.Random(4), side.root, store))
            assert len({json.dumps(args) for args in drawn}) == len(drawn) == 1575
            words = json.dumps(drawn)
            assert not any(name in words for name in ("Zinc", "Oak", "renamed", str(side.root)))
            for args in drawn[:60]:
                assert side.python(args) == side.python(args)
                assert (await side.same(args))["findings"]
            # The table words the same call.
            frame = await asyncio.to_thread(side.frame, FOUR)
            for part, (module, function) in kind.state.items():
                frame["state"][part] = await asyncio.to_thread(getattr(importlib.import_module(module), function), side.root)
            args = {"categories": FOUR}
            served = await asyncio.to_thread(lambda: side.engine.request(kind.operation, args, **frame))
            assert served.status == "served", served.reason
            assert json.dumps(served.reply, ensure_ascii=False) == json.dumps(getattr(commands, kind.function)(side.root, **args), ensure_ascii=False)

    asyncio.run(scenario())
    assert side.told == {"served": 60}


def free_of(tier: str) -> set[str]:
    """The categories that a rule of this kind does not touch."""
    return {FACETS, NAMES} if tier == "readonly" else set()


@pytest.mark.parametrize("tier", ["readonly", "excluded"])
def test_a_vault_with_an_access_rule_is_answered_only_where_it_does_not_count(side, clock, tier):
    async def scenario():
        async with serving():
            await side.write({
                "Notes/Zinc.md": grown(14, "project: garden", title="A renamed bench"), "Entities/Concepts/Oak.md": entity("# Oak\n\n## Traits\n\n- Oak is hard.\n")})
            ask(side, "Notes/Zinc.md")
            assert len((await side.same({"categories": FOUR}))["findings"]) == 4
            rules = access.access_config_path(side.root)
            rules.parent.mkdir(parents=True, exist_ok=True)
            rules.write_text(f"{tier}:\n  - Notes/\n  - Entities/\n")
            # A page that nobody may write has facets and a name all the same, and Python does not ask there.
            free = free_of(tier)
            for category in FOUR:
                if category in free:
                    assert (await side.same({"categories": [category]}))["findings"]
                else:
                    await side.refused({"categories": [category]}, "governance")
            rules.unlink()
            await side.same({"categories": FOUR})

    asyncio.run(scenario())
    assert side.told == {"served": 2 + len(free_of(tier)), "governance": 4 - len(free_of(tier))}
