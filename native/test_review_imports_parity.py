"""Compare the engine's list of what the imports propose with Python's: ``op_review_memory`` in the mode ``adoption``.

Python is the oracle, on the same vault. A reply must be the same text, with the keys in Python's order at every depth.
The runs and their proposals are made by Python's own functions, and the tests then break the files. Every case that the
engine leaves to Python names the reason, and each test counts what the engine served.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import importlib
import json
import os
import random
import shutil
import subprocess
import sys
import time
import unicodedata
from collections import Counter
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
from test_search_parity import serving, settled

from evermatter import (
    access,
    adoption_proposals,
    adoption_run,
    commands,
    find,
    init,
    read_engine_client,
    read_engine_review_state,
    review_state,
)
from evermatter.collection_store import connection
from evermatter.governance import policy
from evermatter.vault_store import derivation
from evermatter.vault_store import media as store_media

REPOSITORY = Path(__file__).resolve().parents[1]
if str(REPOSITORY / "benchmarks") not in sys.path:
    sys.path.insert(0, str(REPOSITORY / "benchmarks"))

from read_conformance import drawn_review_imports, drawn_reviews  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# The shared fixtures of `tests/`, as `test_review_parity` holds them.
for _name, _held in vars(reviews.conftest).items():
    if isinstance(_held, type(reviews.conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

TODAY = dt.date(2026, 7, 14)
ASKED = {"mode": "adoption"}
STATES = ("open", "all", "snoozed", "dismissed", "competing")
page = reviews.page


class Side(reviews.Side):
    """The two answers to the list, with the part of the frame that names the vault's runs and decisions."""

    def frame(self) -> dict:
        frame = super().frame()
        frame["state"]["review"] = read_engine_review_state.imports_frame_state(self.root)
        return frame

    @property
    def runs(self) -> Path:
        return self.root / self.managed / adoption_run.RUNS_DIR

    @property
    def ledger(self) -> review_state.ReviewStateStore:
        return review_state.ReviewStateStore(self.root)

    def run(self, name: str, proposals: list | None = None, **fields) -> Path:
        """A run as its files say it, for the shapes that Python's own functions never write."""
        self.document(name, {"run_id": name, "run_ref": f"evermatter://adoption/run/{name}", "phase": "applied", "created": "2026-07-01", **fields})
        if proposals is not None:
            self.proposals(name, {"proposals": proposals})
        return self.runs / name

    def document(self, name: str, document, file: str = "run.json") -> None:
        text = document if isinstance(document, bytes) else json.dumps(document, ensure_ascii=False).encode()
        (self.runs / name).mkdir(parents=True, exist_ok=True)
        (self.runs / name / file).write_bytes(text)

    def proposals(self, name: str, document) -> None:
        self.document(name, document, "proposals.json")

    async def made(self, work, *args):
        """What a function of Python's own that writes pages gives. The store lets one thread write."""
        return await asyncio.to_thread(store_media.on_store_thread, self.root, lambda: work(self, *args))

    async def imported(self, *args) -> tuple[dict, list[str]]:
        """A run that Python started, planned and applied, and the pages that it made, which have their files."""
        run, made = await self.made(imported, *args)
        await settled(self.root, made)
        return run, made

    async def shown(self, **more) -> list[str]:
        """The titles of the items that both sides show."""
        return [item["title"] for item in (await self.same({**ASKED, **more}))["items"]]

    async def fails(self, reason: str = "page_unported", **more) -> None:
        """Python answers this with an error of its own, which the engine leaves to it."""
        try:
            told = await asyncio.to_thread(self.python, {**ASKED, **more})
        except Exception:  # noqa: BLE001 -- whatever error it is, it is Python's to tell
            told = None
        assert told is None, "Python answers this one"
        await self.refused({**ASKED, **more}, reason)


@pytest.fixture(params=list(reviews.LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, reviews.LAYOUTS[request.param])


def item(title: str, sources: dict[str, str] | None = None, **fields) -> dict:
    """One proposal of a compilation as `propose` stores it, bound to pages by the hashes in ``sources``."""
    review = hashlib.sha256(title.encode()).hexdigest()[:24]
    return {"proposal_id": f"p-{title}", "review_id": review, "ref": adoption_proposals.adoption_review_ref(review),
            "fingerprint": "0" * 16, "kind": "compilation", "why": "They belong together.", "payload": {"title": title, "sources": list(sources or ())},
            "bindings": {"run_fingerprint": "f" * 16, "sources": sources or {}}, "status": "proposed", "contract_findings": [],
            "submitted_at": "2026-07-14", **fields}


def decide(side: Side, shown: dict, action: str, **more) -> None:
    review = adoption_proposals.parse_adoption_review_ref(shown["ref"])
    side.ledger.apply(review, shown["fingerprint"], action=action, **more)


def imported(side: Side, folder: str = "Old shelf", notes: tuple[str, ...] = ("Saw", "Plane")) -> tuple[dict, list[str]]:
    """A run that Python started, planned and applied, and the pages that it made. Where the vault itself is the managed
    folder, every page is governed already but those that wait in the folder for imports."""
    folder = folder if side.managed else f"_Imports/{folder}"
    shelf = side.root / folder
    shelf.mkdir(parents=True, exist_ok=True)
    for name in notes:
        (shelf / f"{name}.md").write_text(f"# {name}\n\nThe {name.lower()} hangs by the door.\n", encoding="utf-8")
    run = adoption_run.start(side.root, path=folder, today=TODAY)["run_id"]
    adoption_run.select(side.root, run_id=run, include=[folder])
    plan = adoption_run.plan(side.root, run_id=run, today=TODAY)
    applied = adoption_run.apply(side.root, run_id=run, plan_id=plan["plan"]["plan_id"], today=TODAY)
    find.clear_cache()
    made = sorted(outcome["target_path"] for outcome in applied["outcomes"].values() if outcome.get("status") == "applied")
    assert len(made) == len(notes), applied["outcomes"]
    return applied, made


def proposed(side: Side, run: dict, *proposals: tuple[str, dict]) -> list[dict]:
    listed = [{"kind": kind, "why": f"why {at}", "payload": payload, "bindings": {"run_fingerprint": run["inventory_fingerprint"]}}
              for at, (kind, payload) in enumerate(proposals)]
    return adoption_proposals.propose(side.root, run_id=run["run_id"], proposals=listed)["proposals"]


def compiled(title: str, sources: list[str]) -> tuple[str, dict]:
    text = f"# {title}\n\n## Observations\n\n- [finding] The bench tools share one wall #bench\n"
    return "compilation", {"sources": sources, "title": title, "note_type": "insight", "content": text}


# --- The runs that Python makes --------------------------------------------------------------


def test_the_open_items_of_a_run_are_the_same_text(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            assert (await side.same(ASKED))["runs"] == []
            run, made = await side.imported()
            await side.made(proposed, run, compiled("Bench wall", made), ("relation", {"from": made[0], "to": made[1], "relation_type": "nope"}))
            reply = await side.same({**ASKED, "limit": 50})
            assert reply["filtered"]["invalid"] == 1 and [shown["kind"] for shown in reply["items"]] == ["compilation"]
            assert reply["items"][0]["state"] == "open" and reply["items"][0]["id"]
            assert set(made) <= side.recorded

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_decision_holds_until_a_bound_page_changes(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            run, made = await side.imported()
            (told,) = await side.made(proposed, run, compiled("Bench wall", made))
            decided = await side.made(lambda side: commands.op_triage_memory(
                side.root, ref=told["ref"], action="dismiss", expected_fingerprint=told["fingerprint"]))
            assert decided["state"] == "dismissed"
            reply = await side.same(ASKED)
            assert (reply["items"], reply["total"], reply["filtered"]["decided"]) == ([], 1, 1)
            assert set(made) <= side.recorded, "the pages decide that nothing is shown"
            assert await side.shown(state="dismissed") == await side.shown(state="all") == ["Bench wall"]
            with (side.root / made[0]).open("ab") as bound:
                bound.write(b"\nIt was moved.\n")
            assert await side.shown() == ["Bench wall"] and await side.shown(state="dismissed") == []
            (side.root / made[0]).unlink()
            assert await side.shown() == ["Bench wall"]

    asyncio.run(scenario())
    assert side.told["served"] == 6


def test_the_limit_is_one_budget_over_all_runs(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            for folder, notes in (("Old shelf", ("Saw", "Plane")), ("Far shelf", ("Awl", "Froe"))):
                run, made = await side.imported(folder, notes)
                await side.made(proposed, run, compiled(f"{folder} one", made), compiled(f"{folder} two", made))
            for limit in (3, 0, 1, 2, 4, 5, -1, None):
                reply = await side.same({**ASKED, "limit": limit})
                expected = min(limit, 4) if limit and limit > 0 else 4
                assert (reply["total"], reply["shown"], len(reply["items"])) == (4, expected, expected)
                assert sum(len(group["items"]) for group in reply["runs"]) == expected

    asyncio.run(scenario())
    assert side.told["served"] == 8


def test_the_findings_of_an_item_name_their_pages(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            run, made = await side.imported()
            # The vault has a page already, so a new one owes a relation.
            await side.made(proposed, run, compiled("Bench wall", made))
            (shown,) = (await side.same(ASKED))["items"]
            assert shown["contract_findings"][0]["code"] == "RELATION_DISPOSITION_MISSING"

            await side.write({"Shelf/Oak table.md": page("Oak table", "x"), "Shelf/Elm.md": page("Elm", "x"), "Shelf/Ash.md": page("Ash", "x"), "Shelf/Yew.md": page("Yew", "x")})
            loose = side.path("Shelf/.Loose.md")
            (side.root / loose).write_text("Only the disk has it.\n")
            told = [{"code": "TAKEN", "severity": "error", "path": side.path("Shelf/Yew.md"), "pages": [side.path("Shelf/Ash.md")],
                     "detail": f"the name is set on {side.path('Shelf/Oak table.md')}, [[{side.path('Shelf/Elm')}|the elm]] and '{loose}'; not on Shelf/None.md"}]
            side.run("told", [item("Told", contract_findings=told)])
            await side.same({**ASKED, "ref": "adoption/run/told"})
            await side.same({**ASKED, "ref": "evermatter://adoption/run/told"})
            assert side.recorded == {side.path(f"Shelf/{name}.md") for name in ("Oak table", "Elm", "Ash", "Yew", ".Loose")}

    asyncio.run(scenario())
    assert side.told["served"] == 3


# --- Which runs there are --------------------------------------------------------------------

#: A run whose file Python cannot read is no run: `load` fails and the list goes on.
UNREADABLE = {
    "empty": b"", "cut": b'{"run_id": "cut", "phase"', "late": b'{"run_id": "late", "inventory": [' + b"1, " * 40_000 + b"}", "trailing": b'{"run_id": "trailing"} x',
    "bytes": b'{"run_id": "bytes", "plan": "\xff"}', "marked": b'\xef\xbb\xbf{"run_id": "marked"}', "raw-line": b'{"run_id": "raw-line", "plan": "a\nb"}',
    "comma": b'{"run_id": "comma",}', "zero": b'{"run_id": "zero", "plan": 01}',
}
#: JSON that Python's `json` reads and no other parser does, or that this port does not hold.
PYTHONS_OWN = {
    "NaN": b'{"run_id": "x", "plan": NaN}', "infinity": b'{"run_id": "x", "plan": [-Infinity]}', "long number": b'{"run_id": 9223372036854775808}',
    "half a pair": b'{"run_id": "x", "run_ref": "\\ud83d"}', "half a pair in a key": b'{"\\udc00": 1}',
}
#: Fields that `_compact_row` counts or cannot count. A run that it cannot count is left out of the list, and served by its name.
COUNTED = {
    "plain": {}, "listed-inventory": {"inventory": [1, 2]}, "null-inventory": {"inventory": None}, "zero-inventory": {"inventory": 0}, "number-inventory": {"inventory": 7},
    "true-inventory": {"inventory": True}, "text-inventory": {"inventory": "abc"}, "map-outcomes": {"outcomes": {"a": {"status": "applied"}, "b": {}}},
    "odd-outcome": {"outcomes": {"a": {}, "b": 7}}, "list-outcomes": {"outcomes": [1]}, "no-outcomes": {"outcomes": []}, "text-selection": {"selection": "abc"},
    "null-selection": {"selection": None}, "paths-selection": {"selection": {"paths": ["a"]}}, "number-paths": {"selection": {"paths": 3}}, "null-paths": {"selection": {"paths": None}},
}


def test_a_run_that_python_cannot_read_or_count_is_skipped_alike(side):
    async def scenario():
        async with serving():
            for name, text in UNREADABLE.items():
                side.run(name, [item(f"of {name}")])
                side.document(name, text)
            for name, fields in COUNTED.items():
                side.run(name, [item(f"of {name}")], **fields)
            (side.runs / "bare").mkdir()
            side.proposals("bare", {"proposals": [item("of bare")]})
            (side.runs / "loose.json").write_text("{}")
            side.run("no-list")
            side.run("stopped", [item("of stopped")], phase="cancelled")
            side.document("listed", [1, 2])
            side.proposals("listed", {"proposals": [item("of listed", status="invalid")]})
            side.document("bad-journal", b"{", "journal.json") or side.document("bad-journal", {"run_id": "bad-journal"})
            side.proposals("bad-journal", {"proposals": [item("of bad-journal")]})
            uncounted = {"number-inventory", "true-inventory", "odd-outcome", "list-outcomes", "text-selection", "number-paths"}
            assert set(await side.shown(limit=0)) == {f"of {name}" for name in set(COUNTED) - uncounted}
            for name in [*UNREADABLE, *COUNTED, "bare", "loose.json", "no-list", "stopped", "listed", "bad-journal", "never"]:
                shown = await side.shown(ref=f"evermatter://adoption/run/{name}")
                assert shown == ([f"of {name}"] if name in COUNTED or name == "stopped" else []), name
            assert (await side.same({**ASKED, "ref": "adoption/run/listed"})), "a reference without a scheme names no run"
            # Python counts the proposals of a file that is no mapping, and fails where it shows one.
            assert (await side.same({**ASKED, "ref": "evermatter://adoption/run/listed"}))["filtered"]["invalid"] == 1
            side.proposals("listed", {"proposals": [item("of listed")]})
            await side.fails(ref="evermatter://adoption/run/listed")

    asyncio.run(scenario())
    assert side.told["served"] == 1 + len(UNREADABLE) + len(COUNTED) + 7 + 2


def test_json_that_python_alone_reads_stays_with_python(side):
    async def scenario():
        async with serving():
            side.run("good", [item("Good")])
            for name, text in PYTHONS_OWN.items():
                side.document("odd", text)
                await side.refused(ASKED, "page_unported")
                await side.refused({**ASKED, "ref": "evermatter://adoption/run/odd"}, "page_unported")
                side.document("odd", {"run_id": "odd"})
                side.proposals("odd", b'{"proposals": [], "more": ' + text + b"}")
                await side.refused(ASKED, "page_unported")
                assert await side.shown(ref="evermatter://adoption/run/good") == ["Good"], name
                (side.runs / "odd/proposals.json").unlink()
            side.document("odd", b"[" * 5_000 + b"]" * 5_000)
            await side.refused(ASKED, "page_unported")
            # The same text in a form that both read: a repeated key has its first place and its last value.
            side.document("odd", rb'{"run_id": "no", "created": "2027", "run_id": "good", "phase": "a\u00e9\ud83d\udc1a", "outcomes": {"a": 1, "a": {}}}')
            assert await side.shown() == ["Good", "Good"], "a run names itself, whatever its folder is called"

    asyncio.run(scenario())
    assert side.told["served"] == len(PYTHONS_OWN) + 1


def test_the_runs_come_newest_first_and_the_equal_ones_by_their_folder(side):
    names = ("b", "a", "B", "é", "e\u0301", "\U0001f41a", "\uffee", "a-", "a b", "10", "9")

    async def scenario():
        async with serving():
            for name in names:
                side.run(name, [item(name)], created="2026-07-01")
            side.run("newest", [item("newest")], created="2026-07-02")
            for name, created in (("number", 20270101), ("none", None), ("list", ["2028"]), ("empty", "")):
                side.run(name, [item(name)], created=created)
            shown = await side.shown(limit=0)
            assert shown == ["newest", *sorted(names), "empty", "list", "none", "number"]
            for name in names:
                assert await side.shown(ref=f"exomem://ADOPTION/Run/any/{name}") == [name]
            # The other Unicode form and the other letter case are other folders.
            assert await side.shown(ref="evermatter://adoption/run/NEWEST") == []
            for other in ("evermatter://adoption/run/", "evermatter://vault/newest", "newest", "", " evermatter://adoption/run/newest"):
                assert await side.shown(limit=0, ref=other) == shown
            for odd in ("..", ".", "a\0b"):
                await side.refused({**ASKED, "ref": f"evermatter://adoption/run/{odd}"}, "name_unresolved")
            for name in ("../newest", "x/y", ".."):
                side.run("renamed", [item("renamed")], run_id=name)
                await side.refused(ASKED, "name_unresolved")
            for name in (None, "", 0, 7, ["a"], "nowhere"):
                side.run("renamed", [item("renamed")], run_id=name)
                assert "renamed" not in await side.shown(limit=0), name

    asyncio.run(scenario())
    assert side.told["served"] == 1 + len(names) + 1 + 5 + 6


def test_generated_journals_change_a_run_alike(side):
    """Python folds the journal into the run, and the engine keeps only the shapes that the list asks for."""
    chance = random.Random(41)
    scalars = (None, True, False, 0, 1, 0.0, 2.5, "", "text", "g", "applied", "cancelled", "2026-08-01", [], ["a"], {}, {"a": 1})
    keys = ("generation", "phase", "run_ref", "created", "outcomes", "selection", "inventory", "plan", "run_id")

    def value(key: str):
        roll = chance.random()
        if key == "outcomes" and roll < 0.7:
            return {name: chance.choice(({}, {"status": "applied"}, {}, {}, 7)) for name in chance.sample("abcd", chance.randrange(4))}
        if key == "selection" and roll < 0.7:
            return chance.choice(({}, {"paths": chance.choice(scalars)}, {"paths": ["a"], "other": 1}))
        if key == "run_ref" and roll < 0.5:
            return {name: chance.choice(scalars) for name in chance.sample("abcd", chance.randrange(4))}
        return chance.choice(scalars)

    def journal() -> dict:
        held = {"generation": chance.choice(("g", "g", "g", "g", "h", None)), "removed": chance.sample(keys[1:], chance.choice((0, 0, 1, 2))),
                "entries": {key: {name: value(key) for name in chance.sample(("a", "b", "c", "paths"), 2)} for key in chance.sample(("outcomes", "selection", "run_ref", "plan"), chance.choice((0, 1, 1, 2)))},
                "dropped": {key: chance.sample(("a", "b", "c", "paths"), 2) for key in chance.sample(("outcomes", "selection", "run_ref", "plan"), chance.choice((0, 1, 1)))},
                "replaced": {key: value(key) for key in chance.sample(keys[1:], chance.choice((0, 1, 1, 2)))}}
        if chance.random() < 0.08:
            held[chance.choice(tuple(held))] = chance.choice(scalars)
        return held

    async def scenario():
        seen: Counter = Counter()
        async with serving():
            for _ in range(150):
                shutil.rmtree(side.runs, ignore_errors=True)
                for name in ("r1", "r2", "r3"):
                    side.run(name, [item(f"of {name}")], generation="g", outcomes={"a": {}, "b": {}}, selection={"paths": ["a"]}, run_ref={"a": 1, "b": 2}, plan={"a": 1})
                    if chance.random() < 0.5:
                        side.run(name, **{"generation": "g", **{key: value(key) for key in chance.sample(keys[1:-1], 3)}})
                    side.document(name, journal(), "journal.json")
                for more in ({}, *({"ref": f"evermatter://adoption/run/{name}"} for name in ("r1", "r2", "r3"))):
                    try:
                        await asyncio.to_thread(side.python, {**ASKED, **more})
                    except Exception:  # noqa: BLE001 -- the engine must leave it to Python, whatever error it is
                        await side.refused({**ASKED, **more}, "page_unported")
                        continue
                    reply = await side.same({**ASKED, **more}, refusals=("page_unported",))
                    seen[len(reply["items"]) if reply else "refused", bool(more)] += 1
        return seen

    seen = asyncio.run(scenario())
    assert side.told["served"] > 500 and side.told["served"] > 5 * side.told["page_unported"], side.told
    assert all(seen[count, False] > 5 for count in (1, 2, 3)) and seen[0, True] > 20 and seen[1, True] > 200, seen


# --- What a proposal says --------------------------------------------------------------------


def test_each_kind_of_proposal_has_the_same_version(side):
    """The version is a hash over the exact JSON text of the payload and over the references that the kind takes from it."""
    texts = ("Shelf/Oak table.md", " /Shelf//Elm.MD ", "Shelf\\Ash.md", "a.md.md", ".md", "md", "", "é世 100%.md", "\u0085x\u00a0", "e\u0301", "tab\there \u2028 \x7f \x00", "~a_b-c.d(e)")
    fields = {"compilation": ("sources", "title"), "entity": ("name",), "relation": ("from", "to"), "supersession": ("old_path",),
              "reconciliation": ("subject_path", "duplicate_of"), "": ("title",), "unknown kind": ("title",)}
    assert set(adoption_proposals.PROPOSAL_KINDS) < set(fields)

    async def scenario():
        async with serving():
            proposals = []
            for kind, names in fields.items():
                proposals += [item(f"{kind} none", kind=kind, payload={}), item(f"{kind} null", kind=kind, payload=None)]
                for at, text in enumerate(texts):
                    payload = {name: ([text, "Shelf/Yew.md"] if name == "sources" else texts[at - place]) for place, name in enumerate(names)}
                    proposals.append(item(f"{kind} {at}", kind=kind, payload={"z": [1, -0.0, 1e16, 1e-7, 2.50, True, None, {"b": {}, "a": []}], "É": text, **payload}))
            proposals += [item("no kind", kind=None), {}, {"status": "open"}, item("odd bindings", bindings=None), item("odd sources", bindings={"sources": None}),
                          item("odd run", bindings={"run_fingerprint": [1, {"a": None}], "sources": {}}), item("one source", payload={"sources": []}),
                          item("named", payload={"title": "", "name": 5, "sources": ["a"]}), item("odd title", payload={"title": {"a": 1}, "sources": ["a"]}),
                          item("odd fields", why=None, contract_findings={}, submitted_at=7, proposal_id=[1], status=0),
                          item("marked", why={"ref": "exomem://vault/a", "fingerprint": "f", "id": "first"}, contract_findings=[[{"fingerprint": "f", "ref": "review/pack/x", "in": {"ref": "x", "fingerprint": "y"}}]]),
                          item("held back", ref="evermatter://review/pack/x")]
            side.run("kinds", proposals)
            reply = await side.same({**ASKED, "limit": 0})
            assert reply["total"] == reply["shown"] == len(proposals)
            assert {shown["kind"] for shown in reply["items"]} == {*fields, None}
            assert len({shown["fingerprint"] for shown in reply["items"]}) > 70

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_list_on_which_python_fails_stays_with_python(side):
    async def scenario():
        async with serving():
            for document in ([], [1], "text", 7, {"proposals": {"a": 1}}, {"proposals": "text"}, {"proposals": 7}, {"proposals": [7]}, {"proposals": [None]}, {"proposals": [item("a"), []]}, b"\xff",
                             b'{"proposals": []} \xff', {"proposals": [item("a", payload="text")]}, {"proposals": [item("a", payload=[1])]}, {"proposals": [item("a", bindings="text")]},
                             {"proposals": [item("a", payload={"sources": 7})]}):
                side.run("odd")
                side.proposals("odd", document)
                await side.fails()
            for document in (b"", b"{", b"[1", {}, {"proposals": None}, {"proposals": 0}, {"proposals": ""}, {"proposals": {}}, {"proposals": []},
                             {"proposals": [item("a", status="invalid", payload=7, bindings=7), item("b", status="applied", payload=7)]}):
                side.proposals("odd", document)
                assert await side.shown() == []
            # Python spells these in its own way.
            for odd in (item("a", payload={"title": None}), item("a", payload={"title": 7}), item("a", kind="entity", payload={"name": ["x"]}),
                        item("a", kind=7), item("a", review_id=7), item("a", kind="entity", payload={"name": None}), item("a", payload={"sources": "text"}),
                        item("a", payload={"sources": [7]}), item("a", kind="relation", payload={"from": 7}), item("a", bindings={"sources": ["Shelf/A.md"]})):
                side.proposals("odd", {"proposals": [odd]})
                await side.refused(ASKED, "page_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 10, "page_unported": 16 + 10}


# --- The bound pages -------------------------------------------------------------------------


def bound(*paths: str, title: str = "Bound") -> dict:
    return item(title, dict.fromkeys(paths, "0" * 64))


def test_a_bound_page_is_hashed_by_its_own_bytes(side):
    composed, decomposed = "Shelf/Café.md", unicodedata.normalize("NFD", "Shelf/Café.md")
    held = {"Shelf/Plain.md": page("Plain", "x"), "Shelf/Windows.md": page("Windows", "a\r\nb\r\n").replace("\n", "\r\n"), "Shelf/Marked.md": "\ufeff" + page("Marked", "x"),
            composed: page("Composed", "x"), "Shelf/Empty.md": "", "Sources/Notes/Kept.md": page("Kept", "x", type="source")}
    loose = {"Shelf/.Loose.md": b"only on the disk", "Shelf/.bytes.md": b"\xff\xfe", "Shelf/.ends.md": b"a\r\nb\rc", "Shelf/.nul.md": b"a\0b", "Shelf/.bare": b"\xef\xbb\xbfno page"}
    gone = ("Shelf/None.md", "Shelf/PLAIN.md", "shelf/Plain.md", decomposed, "Nowhere/at/all.md", "Shelf/Plain.md/below.md", "Shelf/Plain")

    async def scenario():
        async with serving():
            await side.write(held)
            for name, text in loose.items():
                (side.root / side.path(name)).write_bytes(text)
            names = [*held, *loose, *gone]
            side.run("each", [bound(side.path(name), title=name) for name in names])
            reply = await side.same({**ASKED, "limit": 0})
            assert [shown["title"] for shown in reply["items"]] == names
            hashed = {*held, *loose} - {"Shelf/.bytes.md"}
            assert side.recorded == {side.path(name) for name in {*held, *loose}}, "a page that is no text decides too"
            # One that is not there is as if it were not bound.
            unbound = adoption_proposals._proposal_fingerprint({"title": "x", "sources": []}, {"run_fingerprint": "f" * 16, "sources": {}}, "compilation")
            assert unbound not in {shown["fingerprint"] for shown in reply["items"]}
            before = {shown["title"]: shown["fingerprint"] for shown in reply["items"]}
            for name in names:
                target = side.root / side.path(name)
                if name in hashed:
                    target.write_bytes(target.read_bytes() + b"\r\n")
            after = {shown["title"]: shown["fingerprint"] for shown in (await side.same({**ASKED, "limit": 0}))["items"]}
            assert {name for name in names if before[name] != after[name]} == hashed
            # The order of the pages is the file's, and changes no version.
            side.run("each", [bound(*map(side.path, names), title="Many"), bound(*map(side.path, reversed(names)), title="Many")])
            (one, two) = (await side.same(ASKED))["items"]
            assert one["fingerprint"] != two["fingerprint"], "the payload lists them in another order"

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_a_saved_page_that_waits_for_its_index_is_hashed_as_its_file_is(side, monkeypatch):
    async def scenario():
        async with serving():
            fresh = side.path("Shelf/Fresh.md")
            side.run("fresh", [bound(fresh)])
            before = (await side.same(ASKED))["items"][0]["fingerprint"]
            assert not side.recorded
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(reads.save, side.root, fresh, page("Fresh", "x"))
                await reads.landed(side.root, fresh)
                assert reads.underived(side.root, fresh), "the case has a page that its index has not reached"
                assert (await side.same(ASKED))["items"][0]["fingerprint"] != before
                assert side.recorded == {fresh}

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_path_or_a_file_that_the_engine_does_not_open_stays_with_python(side, tmp_path):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Plain.md": page("Plain", "x")})
            shelf = side.root / side.path("Shelf")
            outside = tmp_path / "outside.md"
            outside.write_text("x")
            for path in ("../outside.md", str(outside), "", "Shelf/../Plain.md", "./Shelf/Plain.md", "Shelf//Plain.md", "Shelf\\Plain.md", " Shelf/Plain.md", "Shelf/Plain.md/", "Shelf/a\0b.md"):
                side.run("odd", [bound(path)])
                await side.refused(ASKED, "name_unresolved")
            (shelf / ".link.md").symlink_to(shelf / "Plain.md")
            (shelf / ".folder").symlink_to(shelf)
            (shelf / ".twice.md").write_text("x")
            os.link(shelf / ".twice.md", shelf / ".again.md")
            for path, reason in ((".link.md", "vault_layout"), (".folder/Plain.md", "vault_layout"), (".twice.md", "page_unported"), (".", None)):
                if reason:
                    side.run("odd", [bound(side.path(f"Shelf/{path}"))])
                    await side.refused(ASKED, reason)
            side.run("odd", [bound(side.path("Shelf"))])
            await side.refused(ASKED, "page_unported")
            # A proposal that the queue only counts reads no page.
            side.run("odd", [bound("../outside.md") | {"status": "applied"}])
            await side.same(ASKED)
            # The files of a run are held to the same rule.
            for name in ("run.json", "proposals.json"):
                side.run("odd", [bound(side.path("Shelf/Plain.md"))])
                file = side.runs / "odd" / name
                file.rename(tmp_path / name)
                file.symlink_to(tmp_path / name)
                await side.refused(ASKED, "vault_layout")
                file.unlink()
                os.link(tmp_path / name, file)
                await side.refused(ASKED, "page_unported")
                file.unlink()
                (tmp_path / name).unlink()
            side.run("odd", [bound(side.path("Shelf/Plain.md"))])
            await side.same(ASKED)
            (side.runs / "linked").symlink_to(side.runs / "odd")
            await side.refused(ASKED, "vault_layout")
            await side.same({**ASKED, "ref": "evermatter://adoption/run/odd"})
            await side.refused({**ASKED, "ref": "evermatter://adoption/run/linked"}, "vault_layout")
            shutil.rmtree(side.runs)
            assert await side.shown() == []
            side.runs.write_text("no folder")
            await side.fails()

    asyncio.run(scenario())
    assert side.told["served"] == 4


# --- The decisions ---------------------------------------------------------------------------


def test_each_state_and_limit_shows_the_same_items(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Plain.md": page("Plain", "x")})
            for name in ("one", "two"):
                side.run(name, [bound(side.path("Shelf/Plain.md"), title=f"{name} {at}") for at in range(6)] + [item(f"{name} bad", status="invalid"), item(f"{name} done", status="applied")])
            items = {shown["title"]: shown for shown in (await side.same({**ASKED, "limit": 0}))["items"]}
            for name in ("one", "two"):
                decide(side, items[f"{name} 0"], "dismiss")
                decide(side, items[f"{name} 1"], "snooze", until="2999-01-01")
                decide(side, items[f"{name} 2"], "snooze", until="2020-01-01")
                decide(side, items[f"{name} 3"], "competing")
            shown = {}
            for state in (*STATES, "", " open ", "OPEN", "closed", "é"):
                for limit in (0, 1, 5, 7, 25, -3):
                    reply = await side.same({**ASKED, "state": state, "limit": limit})
                    shown[state, limit] = [held["state"] for held in reply["items"]]
                    assert reply["filtered"] == {"decided": 6 if state == "open" else 0, "invalid": 2, "applied": 2}
            assert shown["open", 0] == ["open"] * 6 and shown["dismissed", 0] == ["dismissed"] * 2 and shown["snoozed", 0] == ["snoozed"] * 2
            assert shown["competing", 0] == shown["closed", 0] == shown["all", 0] and set(shown["all", 0]) == {"open", "dismissed", "snoozed", "competing"}

    asyncio.run(scenario())
    assert side.told["served"] == 61


def test_a_snooze_ends_on_the_local_day(side, monkeypatch):
    utc = dt.datetime.now(dt.UTC)
    # At any hour one of these two zones has another day than UTC.
    monkeypatch.setenv("TZ", "Etc/GMT-14" if utc.hour >= 11 else "Etc/GMT+12")
    time.tzset()
    try:
        local, today = dt.date.today(), dt.datetime.now(dt.UTC).date()
        assert local != today

        async def scenario():
            async with serving():
                side.run("days", [item("Early"), item("Late")])
                early, late = (await side.same(ASKED))["items"]
                decide(side, early, "snooze", until=min(local, today).isoformat())
                decide(side, late, "snooze", until=max(local, today).isoformat())
                states = [shown["state"] for shown in (await side.same({**ASKED, "state": "all"}))["items"]]
                assert states == ["open" if local > today else "snoozed", "snoozed"], "a snooze holds through its last day"

        asyncio.run(scenario())
    finally:
        monkeypatch.undo()
        time.tzset()
    assert side.told["served"] == 2


def test_a_file_of_decisions_that_python_would_refuse_or_change_stays_with_python(side):
    async def scenario():
        async with serving():
            side.run("one", [item("One")])
            (shown,) = (await side.same(ASKED))["items"]
            decide(side, shown, "dismiss")
            assert await side.shown() == []
            whole = json.loads(side.ledger.path.read_bytes())
            for bad in (b"{", b"[]", b"\xff", json.dumps({**whole, "version": 3}).encode(), json.dumps({**whole, "records": []}).encode()):
                side.ledger.path.write_bytes(bad)
                await side.refused(ASKED, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == 2


# --- What comes during the call --------------------------------------------------------------


async def interrupted(side: Side, engine, folder: Path, change) -> read_engine_client.EngineReply:  # noqa: F811
    """The reply to a request that the engine was held in, where it had ``folder`` open, until ``change`` was done."""
    for _ in range(30):
        frame = await asyncio.to_thread(side.frame)
        with reviews.held_at(folder, engine[0]) as reached:
            asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "review", ASKED, **frame))
            during = await asyncio.to_thread(reached)
            if during:
                change()
        served = await asking
        if during:
            return served
    raise AssertionError("the engine was never held in the folder")


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_call_leaves_the_list_to_python(side, engine, rule):  # noqa: F811
    async def scenario():
        async with serving():
            await side.write({"Shelf/Plain.md": page("Plain", "x")})
            side.run("one", [bound(side.path("Shelf/Plain.md"))])
            # A long listing leaves the time to stop the engine in it.
            for at in range(20_000):
                (side.runs / f"note {at}.txt").touch()
            await side.same(ASKED)
            rules = access.access_config_path(side.root) if rule == "access" else policy.governance_root(side.root) / "rules" / "shelf.yaml"

            def come() -> None:
                rules.parent.mkdir(parents=True, exist_ok=True)
                rules.write_text("excluded:\n  - Shelf/\n")
            served = await interrupted(side, engine, side.runs, come)
            assert (served.status, served.reason) == ("not_served", "governance"), served
            await side.refused(ASKED, "governance")

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_file_or_a_run_that_changes_after_it_was_read_leaves_the_list_to_python(side, engine):  # noqa: F811
    """The engine is held while it reads a large bound page, after it read the files of the run."""
    async def scenario():
        async with serving():
            large = side.root / side.path("Shelf/.large/Large.md")
            large.parent.mkdir(parents=True)
            large.write_bytes(b"The bench is long.\n" * 2_000_000)
            first, missing = side.path("Shelf/.first.md"), side.path("Shelf/.none.md")
            (side.root / first).write_text("one")

            side.run("waits", [item("Waits")])
            waits = side.runs.parent / "waits"
            (side.runs / "waits").rename(waits)

            def begin() -> None:
                if (side.runs / "waits").exists():
                    (side.runs / "waits").rename(waits)
                (side.runs / "bare").mkdir(exist_ok=True)
                (side.root / missing).unlink(missing_ok=True)
                (side.runs / "one/journal.json").unlink(missing_ok=True)
                side.run("one", [bound(first, missing, side.path("Shelf/.large/Large.md"))])
            begin()
            await side.same(ASKED)
            changes = {
                "run": lambda: side.document("one", {"run_id": "one", "phase": "other"}),
                "proposals": lambda: side.proposals("one", {"proposals": [item("Other")]}),
                "journal": lambda: side.document("one", {}, "journal.json"),
                "same text": lambda: os.utime(side.runs / "one/run.json"),
                "page": lambda: (side.root / first).write_text("two"),
                "missing page": lambda: (side.root / missing).write_text("It came."),
                "run that comes": lambda: waits.rename(side.runs / "waits"),
                "folder that goes": lambda: (side.runs / "bare").rmdir(),
            }
            for name, change in changes.items():
                for _ in range(30):
                    frame = await asyncio.to_thread(side.frame)
                    with reviews.held_at(large, engine[0]) as reached:
                        asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "review", ASKED, **frame))
                        during = await asyncio.to_thread(reached)
                        if during:
                            change()
                    served = await asking
                    if during:
                        break
                assert during and (served.status, served.reason) == ("not_served", "page_unported"), (name, served)
                begin()
                await side.same(ASKED)

    asyncio.run(scenario())
    assert side.told["served"] == 9


def test_a_run_on_another_mount_stays_with_python(side, engine, runtime_dir, tmp_path):  # noqa: F811
    enter = ["unshare", "-Urm"]
    try:
        able = subprocess.run([*enter, "true"], capture_output=True, timeout=30, check=False).returncode == 0
    except FileNotFoundError:
        able = False
    if not able:
        pytest.skip("this machine lets no test make a mount of its own (`unshare -Urm`)")

    async def scenario():
        async with serving():
            side.run("one", [item("One")])
            side.run("hung", [item("Hung")])
            await side.same(ASKED)
            address = runtime_dir / "mounted.sock"
            elsewhere = tmp_path / "elsewhere"
            shutil.copytree(side.runs / "hung", elsewhere)
            started = [engine[0].args[0], "--socket", address, "--memory-grant-bytes", "1", "--watch-stdin"]
            process = subprocess.Popen([*enter, "sh", "-ec", 'mount --bind "$1" "$2"; shift 2; exec "$@"', "sh", elsewhere, side.runs / "hung", *started], stdin=subprocess.PIPE)
            try:
                ends = time.monotonic() + 60
                while not address.exists():
                    assert process.poll() is None and time.monotonic() < ends, "the engine did not start"
                    await asyncio.sleep(0.01)
                side.engine = read_engine_client.ReadEngineClient(address, **PATIENT)
                side.engine.reopen_store(1)
                await side.refused(ASKED, "vault_layout")
                assert await side.shown(ref="evermatter://adoption/run/one") == ["One"]
            finally:
                process.stdin.close()
                process.wait(timeout=60)

    asyncio.run(scenario())
    assert side.told == {"served": 2, "vault_layout": 1}


# --- The drawer ------------------------------------------------------------------------------


def test_the_drawn_requests_are_answered_as_python_answers_them(side):
    kind = drawn_reviews.KINDS["review_imports"]

    def drawn(seed: int) -> list[dict]:
        return list(kind.draw(random.Random(seed), side.root, connection.store_path(side.root)))

    async def scenario():
        async with serving():
            await side.write({"Shelf/Plain.md": page("Plain", "x")})
            none = drawn(3)
            assert len(none) >= 200 and not any("ref" in args for args in none)
            for name in ("quince", "medlar", "sorrel"):
                side.run(name, [bound(side.path("Shelf/Plain.md"), title=f"{name} {at}") for at in range(30)])
            for at, shown in enumerate((await side.same({**ASKED, "limit": 0}))["items"]):
                if at % 5:
                    decide(side, shown, ("dismiss", "snooze", "competing", "dismiss")[at % 5 - 1], **({"until": "2999-01-01"} if at % 5 == 2 else {}))
            side.document("odd", b"{")
            requests = drawn(3)
            assert requests == drawn(3) != drawn(4)
            assert len({json.dumps(args, sort_keys=True) for args in requests}) == len(requests) >= 200
            assert {args.get("state") for args in requests} == {None, *review_state.VALID_VIEWS}
            assert {None, 0, 1} < {args.get("limit") for args in requests}
            assert {args.get("ref") for args in requests} == {None, *(f"evermatter://adoption/run/{name}" for name in ("quince", "medlar", "sorrel", "odd"))}
            held, sizes = side.ledger.path.read_bytes(), Counter()
            for args in requests:
                assert await asyncio.to_thread(side.python, args) == await asyncio.to_thread(side.python, args), "Python gives the same bytes twice"
                sizes[(await side.same(args))["shown"]] += 1
            assert side.ledger.path.read_bytes() == held, "a call writes nothing"
            assert len(sizes) > 20, sizes
            assert (kind.operation, kind.function) == ("review", "op_review_memory")
            part = {name: getattr(importlib.import_module(module), function)(side.root) for name, (module, function) in kind.state.items()}
            assert part == {"review": side.frame()["state"]["review"]}, "the table names what these tests send"
            side.proposals("odd", b"[]")
            side.document("odd", {"run_id": "odd"})
            for args in requests[:60]:
                if args.get("ref") in (None, "evermatter://adoption/run/odd"):
                    await side.refused(args, "page_unported")
                else:
                    await side.same(args)

    asyncio.run(scenario())
    assert side.told["served"] > drawn_review_imports.COUNT and side.told["page_unported"] > 20


# --- What the engine leaves to Python --------------------------------------------------------


def test_every_other_caller_and_argument_stays_with_python(side):
    async def scenario():
        async with serving():
            side.run("one", [item("One")])
            await side.same({**ASKED, "path": None, "categories": None, "ref": None, "limit": None})
            for more in ({"state": None}, {"state": 3}, {"limit": 2.5}, {"limit": "3"}, {"ref": 7}, {"path": "Shelf/Slip.md"}, {"query": "x"}, {"tag": "x"},
                         {"categories": []}, {"continuation": "x"}, {"unknown": True}):
                await side.refused({**ASKED, **more}, "args_unported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(ASKED, "not_owner", principal=who(is_owner=False))
            await side.refused(ASKED, "connector_boundary", principal=who(unrestricted=False))
            held = lambda **change: lambda state: {**state, "read": {**state["read"], "vault": {**state["read"]["vault"], **change}}}  # noqa: E731
            await side.refused(ASKED, "governance", state=held(policy_empty=False))
            await side.refused(ASKED, "file_mode", state=held(store_mode=False))
            await side.refused(ASKED, "vault_layout", state=held(layout="unmanaged"))
            await side.refused(ASKED, "bad_frame", state=lambda state: {name: sent for name, sent in state.items() if name != "review"})
            # The state of the other reviews has no part for this list.
            await side.refused(ASKED, "not_ported", state=lambda state: {**state, "review": read_engine_review_state.review_frame_state()})
            await side.refused(ASKED, "deadline", budget_ms=lambda _budget: 1)

    asyncio.run(scenario())
    assert side.told["served"] == 1
