"""``connect_memory`` with ``suggest-relations`` through Python and through the built read engine, at one store revision.

Python is the oracle, as in ``test_connect_parity``, whose vault and helpers this file uses. Each call names what the
engine does with it: serve Python's reply byte for byte, or refuse with one reason. Each test runs in both layouts of a
vault.

``PYTHONPATH=src:tests:benchmarks:native pytest -p conftest native/test_relation_suggest_parity.py`` runs it.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
import yaml

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_connect_parity import (  # noqa: E402
    Side,
    fail_derivation,
    page,
    page_id,
    relation,
    run,
    silence,
)
from test_hunt_Q1 import mounted  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_vector_search_parity import WORDS, embedded, install_encoder  # noqa: E402

from evermatter import (  # noqa: E402
    embeddings,
    index_paths,
    init,
    read_engine_client,
    read_engine_relation_suggest_state,
    readiness,
    relation_queue,
    review_state,
)

pytestmark = pytest.mark.timeout(400)

SUGGEST = "suggest-relations"


class Suggesting(Side):
    """A vault with the engine open on it, asked for relations."""

    def state(self, held: dict) -> dict:
        return {
            **super().state(held),
            "relation_suggest": read_engine_relation_suggest_state.relation_suggest_frame_state(self.root),
        }

    async def ask(self, args: dict, **frame):
        def granted(store: dict) -> dict:
            """The door names the vectors among the files of the request."""
            sidecar = index_paths.sidecar_path(self.root).name
            held = Path(store["root"]) / sidecar
            if held.exists():
                store["files"][sidecar] = read_engine_client.file_identity(held)
            return store
        return await super().ask(args, **{"store": granted, **frame})

    async def suggested(self, **args) -> list[dict]:
        """The candidates of Python's reply, which the engine gives too. The door gets a record of each page in them."""
        served = await self.ask({"operation": SUGGEST, **args})
        oracle = await self.same(operation=SUGGEST, **args)
        released = {record["path"] for record in served.records}
        for candidate in oracle["candidates"]:
            evidence = candidate["evidence"]
            targets = {held.get("target") for held in evidence.get("matches", ())}
            named = {candidate["to"], evidence.get("source_path"), evidence.get("shared_source"), *targets} - {None}
            assert named <= released, (args, candidate)
        return oracle["candidates"]

    async def goes_back(self, reason: str, **args) -> None:
        await self.refused(reason, operation=SUGGEST, **args)


@pytest.fixture(params=["nested", "root"])
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Suggesting(root, engine_client, request.param == "nested")


@pytest.fixture
def near(side, tmp_path, monkeypatch):
    """The same vault, whose pages get vectors of the small encoder of the search tests."""
    install_encoder(tmp_path / "model", monkeypatch)
    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    readiness.reset()
    yield side
    readiness.reset()


def pairs(candidates: list[dict]) -> list[tuple[str, str]]:
    return [(Path(candidate["to"]).stem, candidate["method"]) for candidate in candidates]


def stated(candidates: list[dict]) -> list[str]:
    """The pages that the header of the page names."""
    return [name for name, method in pairs(candidates) if method == "frontmatter_sources"]


def old(at: int, title: str, body: str = "", **front) -> str:
    """A page that is not current. The relation queue reviews no candidate of it, so the engine serves it."""
    return page(at, title, body, **{"status": "archived", **front})


def options(candidate: dict) -> list[str]:
    return [option["key"] for option in candidate["options"]]


# --- A draft ---------------------------------------------------------------------------------


def test_the_links_of_a_draft_are_pythons(side):
    notes = side.notes
    short = notes.removeprefix(side.base)
    pages = {
        f"{notes}/Rope walk.md": page(1, "The rope walk"),
        f"{notes}/Tar kettle.md": page(2, "Tar kettle"),
        f"{notes}/Old/Awl.md": page(3, "Awl"),
        f"{notes}/New/Awl.md": page(4, "Awl"),
        f"{notes}/Bare slip.md": "No header and no line end",
        f"{notes}/Empty slip.md": "",
        f"{notes}/Header slip.md": "---\ntype: insight\ntitle: Header slip\n---",
        f"{notes}/Caf\u00e9 bench.md": page(5, "Caf\u00e9 bench"),
        f"{notes}/Shout.MD": page(6, "Shout"),
        f"{notes}/Twice.md.md": page(7, "Twice over"),
        f"{side.base}Sources/Articles/Worn plan.md": page(8, "Worn plan", type="source"),
    }
    body = (
        f"[[Tar kettle]] then [[Rope walk|the walk]] and [[{notes}/Rope walk#Hemp]].\n\n[[The rope walk]] [[Tar kettle]]\n"
        f"[[{short}/Tar kettle.md]] [[tar KETTLE]] [[ Tar kettle ]] [[Awl]] [[No such page]] [[No such/page]] [[#Hemp]]\n"
        f"[[Bare slip]] [[Empty slip]] [[Header slip]] [[Caf\u00e9 bench]] [[Cafe\u0301 bench]] [[]] [[|x]] [[{notes}/]]\n\n"
        "```\n[[Awl]] [[Worn plan]]\n```\n\n`[[Worn plan]]`\n"
    )

    async def scenario():
        await side.fill(pages)
        found = await side.suggested(draft_title="Hemp", draft_body=body)
        names = [Path(candidate["to"]).stem for candidate in found]
        assert names[:3] == ["Tar kettle", "Rope walk", "Bare slip"] and len(names) == len(set(names))
        assert found[1]["evidence"] == {"target": "Rope walk"} and found[0]["from"] == "draft:Hemp"
        for limit in (0, 1, 3, 50, -2):
            assert len(await side.suggested(draft_title="Hemp", draft_body=body, limit=limit)) == min(max(limit, 0), len(names))
        assert (await side.suggested(draft_body="[[Awl]] [[Rope walk]]"))[0]["from"] == "draft:untitled"
        for draft in ({}, {"draft_title": "Hemp"}, {"draft_body": ""}, {"draft_body": "No link."},
                      {"draft_body": "[[No such page]] [[Twice.md]]"}, {"path": "", "draft_body": "[[Rope walk]]"},
                      {"draft_body": "[[Rope walk]]", "include_model_suggestions": True},
                      {"draft_title": "A/B: caf\u00e9 ", "draft_body": "[[Rope walk]]"}):
            await side.suggested(**draft)
        assert (await side.oracle({"operation": SUGGEST, "include_model_suggestions": True}))["warnings"]
        # A replaced Source says nothing.
        assert pairs(await side.suggested(draft_body="[[Worn plan]] [[Rope walk]]")) == [("Worn plan", "wikilink"), ("Rope walk", "wikilink")]
        silence(side, 8)
        assert pairs(await side.suggested(draft_body="[[Worn plan]] [[Rope walk]]")) == [("Rope walk", "wikilink")]
        # Shapes that Python reads by rules that the engine does not have.
        for link in ("Shout", "Twice.md.md", "Twice over", "Rope `x` walk"):
            await side.goes_back("page_unported", draft_body=f"[[{link}]]")
        await side.goes_back("args_unported", draft_body="[[Rope walk]]", draft_title="a/../Rope walk")
        for args in ({"limit": True}, {"limit": None}, {"depth": 2}, {"include_model_suggestions": "yes"}):
            await side.goes_back("args_unported", draft_body="[[Rope walk]]", **args)

    run(side, scenario)


def test_a_draft_that_has_the_name_of_a_page_goes_back(side):
    async def scenario():
        await side.fill({f"{side.notes}/Rope walk.md": page(1, "Rope walk")})
        await side.suggested(draft_title="Hemp", draft_body="[[Rope walk]]")
        (side.root / "draft:Hemp.md").write_text(page(None, "Hemp"), encoding="utf-8")
        await side.goes_back("args_unported", draft_title="Hemp", draft_body="[[Rope walk]]")

    run(side, scenario)


# --- A page: its links and its Sources --------------------------------------------------------


def test_the_links_of_a_page_are_pythons(side):
    notes, entities = side.notes, f"{side.base}Entities"
    rows = "- [[Tar kettle]]\n- [[Rope walk#Hemp|the walk]]\n- [[Oak bench]]\n- [[Ada Moor]]\n- [[Hemp works]]\n- [[Bare slip]]\n"
    pages = {
        f"{notes}/Rope walk.md": page(1, "Rope walk"),
        f"{notes}/Tar kettle.md": page(2, "Tar kettle", type="pattern"),
        f"{entities}/Concepts/Oak bench.md": page(3, "Oak bench", type="entity", entity_type="concept"),
        f"{entities}/People/Ada Moor.md": page(4, "Ada Moor", type="entity", entity_type="person"),
        f"{entities}/Organizations/Hemp works.md": page(5, "Hemp works", type="entity", entity_type="Companies"),
        f"{notes}/Bare slip.md": "No header and no line end",
        f"{notes}/Odd kind.md": page(6, "Odd kind", type="no-such-type"),
        f"{notes}/One.md": old(10, "One", "See [[Tar kettle]]."),
        f"{notes}/Several.md": old(11, "Several", f"{rows}\n```\n[[Odd kind]]\n```\n[[Tar kettle]] [[No such page]] [[Several]]"),
        f"{notes}/None.md": old(12, "None"),
        f"{notes}/Only a header.md": "---\ntype: insight\nstatus: archived\ntitle: Only a header\n---",
        f"{notes}/Empty slip.md": "",
        f"{notes}/Loose slip.md": "[[Tar kettle]] and [[Odd kind]]",
        f"{entities}/People/Bo Moor.md": old(13, "Bo Moor", rows, type="entity", entity_type="person"),
        f"{entities}/People/Cy Moor.md": old(14, "Cy Moor", rows, type="entity", entity_type="no-such-type"),
        f"{entities}/People/Di Moor.md": old(15, "Di Moor", rows, type="entity"),
    }

    async def scenario():
        await side.fill(pages)
        assert pairs(await side.suggested(path="One")) == [("Tar kettle", "wikilink")]
        several = await side.suggested(path=f"{notes}/Several.md", limit=50)
        assert [name for name, _ in pairs(several)] == ["Tar kettle", "Rope walk", "Oak bench", "Ada Moor", "Hemp works", "Bare slip", "Several"]
        assert several[1]["evidence"] == {"source_path": f"{notes}/Several.md", "target": "Rope walk#Hemp"}
        assert len({tuple(options(candidate)) for candidate in several}) > 1
        for limit in (0, 1, 50, -1):
            assert len(await side.suggested(path="Several", limit=limit)) == min(max(limit, 0), 7)
        for name in ("None", "Only a header", "Empty slip", "No such page", f"{notes}/No such page.md"):
            assert await side.suggested(path=name) == []
        assert len(await side.suggested(path="Loose slip")) == 2
        for name in ("Bo Moor", "Cy Moor", "Di Moor"):
            assert len(await side.suggested(path=name, limit=50, include_model_suggestions=True)) == 6
        # The draft's arguments say nothing beside a path.
        await side.suggested(path="One", draft_title="Hemp", draft_body="[[Rope walk]]")

    run(side, scenario)


def test_the_sources_of_a_page_are_pythons(side):
    notes, sources = side.notes, f"{side.base}Sources/Articles"
    short = sources.removeprefix(side.base)
    pages = {
        f"{sources}/Tar plan.md": page(1, "Tar plan", type="source"),
        f"{sources}/Hemp plan.md": page(2, "Hemp plan", type="source"),
        f"{sources}/Caf\u00e9 plan.md": page(3, "Caf\u00e9 plan", type="source"),
        f"{notes}/One.md": old(10, "One", "[[Tar plan]]", sources=["[[Tar plan#Part|the plan]]"]),
        f"{notes}/Several.md": old(11, "Several", sources=[
            f"{sources}/Tar plan.md", f"[[{short}/Hemp plan]]", f"{short}/Hemp plan", "[[Tar plan]] and [[Hemp plan]]", None, 3,
            {"kept in": "[[Cafe\u0301 plan]]"},
        ]),
        f"{notes}/Text.md": old(12, "Text", sources="[[Hemp plan]]"),
        f"{notes}/None.md": old(13, "None", sources=[]),
        f"{notes}/Block.md": "---\ntype: insight\nstatus: archived\nsources:\n\n  - [[Tar plan]]\n\n  - '[[Hemp plan]]'\n---\nText",
    }
    back = {
        "Missing": ["[[No such plan]]"], "Bare name": ["Tar plan"], "Other case": [f"{sources}/tar plan.md"],
        "Other form": [f"{sources}/Cafe\u0301 plan.md"], "Folder": [f"{sources}/"], "Shout": [f"{sources}/Tar plan.MD"],
        "Twice": [f"{sources}/Tar plan.md.md"], "Mapping": [{"b": "[[Tar plan]]", "a": "[[Hemp plan]]"}], "Part": ["[[#Part]]"],
    }

    async def scenario():
        await side.fill(pages | {f"{notes}/{name}.md": old(20 + at, name, sources=held) for at, (name, held) in enumerate(back.items())})
        assert pairs(await side.suggested(path="One"))[:2] == [("Tar plan", "wikilink"), ("Tar plan", "frontmatter_sources")]
        several = await side.suggested(path="Several")
        assert stated(several) == ["Tar plan", "Hemp plan", "Caf\u00e9 plan"]
        assert several[0]["relation_type"] and several[0]["relation_label"] and "options" not in several[0]
        assert stated(await side.suggested(path="Text")) == ["Hemp plan"] and await side.suggested(path="None") == []
        for name in back:
            await side.goes_back("page_unported", path=name)
        # Whatever Python makes of it, the engine says the same or nothing.
        served = await side.ask({"operation": SUGGEST, "path": "Block"})
        if served.status == "served":
            await side.suggested(path="Block")
        else:
            assert served.reason == "page_unported"
        # A replaced Source is no target.
        silence(side, 1)
        assert stated(await side.suggested(path="Several")) == ["Hemp plan", "Caf\u00e9 plan"]
        assert await side.suggested(path="One") == [] and await side.suggested(path="Tar plan") == []

    run(side, scenario)


# --- A page: what the graph holds ------------------------------------------------------------


#: Two relations of the vault itself: one stands for the Sources of a page, with a second spelling, and one settles.
REGISTRY = yaml.safe_dump({"schema_version": 1, "extensions": {
    "shop.cut_from": relation("Made of the plan", parent="derived_from", aliases=["sawn_from"]),
    "shop.mends": relation("Ends the fault", parent="resolves", aliases=["repairs"],
                           endpoints={"subject": ["role:compiled"], "object": ["entity:concept"]}),
}}, sort_keys=False)


def unit(kind: str, text: str, name: str | None = None, *relations: str) -> str:
    rows = [f"- id: {name}"] * bool(name) + [f"- relations: {', '.join(relations)}"] * bool(relations)
    return f"## {kind}\n" + "".join(f"{row}\n" for row in rows) + f"\n{text}\n\n"


def of(candidates: list[dict], method: str) -> list[str]:
    return [name for name, made in pairs(candidates) if made == method]


def test_pages_that_share_a_source_are_pythons(side):
    notes, sources = side.notes, f"{side.base}Sources/Articles"
    pages = {
        f"{side.base}_Schema/relation-registry.yaml": REGISTRY,
        **{f"{sources}/{name}.md": page(at, name, type="source") for at, name in enumerate(("Tar plan", "Hemp plan", "Oak plan", "Awl plan"), 1)},
        f"{notes}/One.md": old(10, "One", sources=["[[Oak plan]]"]),
        f"{notes}/Two.md": old(11, "Two", sources=["[[Oak plan]]"]),
        f"{notes}/Several.md": old(12, "Several", "## Relations\n\n- sawn_from [[Hemp plan]]\n", sources=["[[Tar plan]]"]),
        f"{notes}/None.md": old(13, "None", sources=["[[Awl plan]]"]),
        f"{notes}/Written.md": page(14, "Written", "## Relations\n\n- derived_from [[Hemp plan]]\n- supports [[Tar plan]]\n"),
        f"{notes}/Alias.md": page(15, "Alias", "## Relations\n\n- shop.cut_from [[Tar plan]]\n"),
        **{f"{notes}/Bench {at:02d}.md": page(30 + at, f"Bench {at:02d}", sources=["[[Tar plan]]"]) for at in range(12)},
    }

    async def scenario():
        await side.fill(pages)
        assert of(await side.suggested(path="One"), "shared_sources") == ["Two"]
        several = of(await side.suggested(path="Several", limit=50), "shared_sources")
        assert several[0] == "Alias" and "Bench 08" in several and "Bench 09" not in several and len(several) == 10
        assert of(await side.suggested(path="None"), "shared_sources") == []
        silence(side, 1)
        assert of(await side.suggested(path="Several", limit=50), "shared_sources") == ["Written"]
        silence(side, 14)
        assert of(await side.suggested(path="Several", limit=50), "shared_sources") == []

    run(side, scenario)


def test_a_cut_between_two_sources_of_one_page_goes_back(side):
    notes, sources = side.notes, f"{side.base}Sources/Articles"
    both = ["[[Tar plan]]", "[[Hemp plan]]"]
    pages = {
        **{f"{sources}/{name}.md": page(at, name, type="source") for at, name in enumerate(("Tar plan", "Hemp plan"), 1)},
        f"{notes}/One.md": old(10, "One", sources=both),
        **{f"{notes}/Bench {at}.md": page(30 + at, f"Bench {at}", sources=both) for at in range(5)},
    }

    async def scenario():
        await side.fill(pages)
        # A pair of pages stays once for its method, however many Sources it shares.
        assert len(of(await side.suggested(path="One", limit=50), "shared_sources")) == 5
        await side.fill({f"{notes}/Anvil.md": page(40, "Anvil", sources=["[[Tar plan]]"])})
        await side.goes_back("page_unported", path="One")

    run(side, scenario)


def test_what_the_units_of_a_page_state_is_pythons(side):
    notes = side.notes
    many = [f"answers: [[Bench {at}]]" for at in range(5)]
    pages = {
        f"{side.base}_Schema/relation-registry.yaml": REGISTRY,
        **{f"{notes}/{name}.md": page(at, name) for at, name in enumerate(("Tar kettle", "Rope walk", "Awl"), 1)},
        **{f"{notes}/Bench {at}.md": page(5 + at, f"Bench {at}") for at in range(5)},
        f"{side.base}Entities/Concepts/Oak bench.md": page(4, "Oak bench", type="entity", entity_type="concept"),
        f"{notes}/One.md": old(20, "One", unit("Claim", "It holds.", "c-1", "answers: [[Tar kettle]]")),
        f"{notes}/Several.md": old(21, "Several", "".join([
            unit("Claim", "It holds.", None, "answers: [[Tar kettle]]", "refines: [[Rope walk]]", "links_to: [[Awl]]"),
            unit("Claim", "It holds.", None, "Answers: [[Tar kettle]]", "supports: [[Several]]"),
            unit("Finding", "It bends.", "f-1", "answers: [[Tar kettle]]", "repairs: [[Oak bench]]", "no_such_word: [[Awl]]"),
        ])),
        f"{notes}/Many.md": old(22, "Many", unit("Claim", "It holds.", "c-1", *many)),
        f"{notes}/Folded.md": old(23, "Folded", "".join(unit("Claim", f"It holds {at}.", None, "answers: [[Awl]]") for at in range(7))),
        f"{notes}/Said.md": old(24, "Said", unit("Claim", "It holds.", "c-1", "answers: [[Awl]]", "answers: [[Tar kettle]]")
                                + "## Relations\n\n- answers [[Awl]]\n"),
        f"{notes}/None.md": old(25, "None", unit("Claim", "It holds.", "c-1")),
        f"{notes}/Twins.md": old(26, "Twins", unit("Claim", "It holds.", "c-1", "supports: [[Awl]]") + unit("Finding", "It bends.", "c-1")),
        f"{notes}/Missing.md": old(28, "Missing", unit("Claim", "It holds.", None, "supports: [[No such page]]")),
        f"{notes}/Part.md": old(27, "Part", unit("Claim", "It holds.", "c-1", "supports: [[Awl#Handle]]")),
    }

    async def scenario():
        await side.fill(pages)
        one = await side.suggested(path="One")
        assert of(one, "unit_relation_lift") == ["Tar kettle"]
        several = [held for held in await side.suggested(path="Several", limit=50) if held["method"] == "unit_relation_lift"]
        assert len(several) == 3 and {held["relation_type"] for held in several} == {"answers", "refines", "repairs"}
        answers = next(held for held in several if held["relation_type"] == "answers")
        assert answers["evidence"]["authoring_units"] == 3 and "kind of" in str([held["relation_label"] for held in several])
        assert len(of(await side.suggested(path="Many", limit=50), "unit_relation_lift")) == 3
        folded = (await side.suggested(path="Folded"))[0]["evidence"]
        assert (folded["authoring_units"], len(folded["units"])) == (7, 5)
        assert of(await side.suggested(path="Said"), "unit_relation_lift") == ["Tar kettle"]
        assert of(await side.suggested(path="None"), "unit_relation_lift") == []
        assert of(await side.suggested(path="Part"), "unit_relation_lift") == ["Awl"]
        for name in ("Twins", "Missing"):
            await side.goes_back("page_unported", path=name)
        silence(side, 1)
        assert of(await side.suggested(path="One"), "unit_relation_lift") == []

    run(side, scenario)


def test_what_two_pages_ask_and_answer_is_pythons(side):
    notes = side.notes
    ask, answer = "Does the tar hold?", "answers: [[Tar kettle]]"
    pages = {
        f"{side.base}_Schema/relation-registry.yaml": REGISTRY,
        f"{notes}/Tar kettle.md": page(1, "Tar kettle"),
        f"{side.base}Entities/Concepts/Oak bench.md": page(2, "Oak bench", type="entity", entity_type="concept"),
        f"{notes}/One.md": old(10, "One", unit("Open question", ask, "q-1")),
        f"{notes}/Asks too.md": page(11, "Asks too", "- [question] Is the rope dry? ^dry\n\n" + unit("Open question", f"  {ask.upper()}?? ")),
        f"{notes}/Asks aloud.md": page(12, "Asks aloud", "- [question] Is the rope dry?\n- [fact, question] does the tar hold\n"),
        f"{notes}/Tells.md": page(13, "Tells", "- [fact] Is the rope dry?\n" + unit("Claim", ask)),
        f"{notes}/Several.md": old(14, "Several", "- [question] Is the rope dry?\n- [question] ?\n\n" + unit("Open question", ask)
                                   + unit("Claim", "It holds.", "c-1", answer, "repairs: [[Oak bench]]")),
        f"{notes}/Answers.md": page(15, "Answers", unit("Finding", "It holds.", "f-1", "resolves: [[Tar kettle]]")
                                    + unit("Finding", "It is mended.", None, "shop.mends: [[Oak bench]]")),
        f"{notes}/Asks too and answers.md": page(16, "Asks too and answers", unit("Open question", ask) + unit("Claim", "It holds.", None, answer)),
        f"{notes}/Supports.md": page(17, "Supports", unit("Claim", "It holds.", None, "supports: [[Tar kettle]]")),
        f"{notes}/Settles one.md": old(18, "Settles one", unit("Claim", "It is mended.", "c-1", "repairs: [[Oak bench]]")),
        f"{notes}/None.md": old(19, "None", unit("Open question", "Who sweeps?")),
    }

    async def scenario():
        await side.fill(pages)
        one = await side.suggested(path="One", limit=50)
        assert of(one, "shared_open_question") == ["Asks aloud", "Asks too and answers", "Asks too"]
        assert of(one, "shared_resolution_target") == []
        several = await side.suggested(path="Several", limit=50)
        assert of(several, "shared_open_question") == ["Asks aloud", "Asks too and answers", "Asks too"]
        # The page that shares a question and an answer stands once among the makers that read the units.
        assert of(several, "shared_resolution_target") == ["Answers", "Settles one"]
        shared = {name: held["evidence"] for (name, _), held in zip(pairs(several), several, strict=True)}
        assert shared["Asks aloud"]["shared_questions"] == 2 and shared["Answers"]["shared_targets"] == 2
        assert of(await side.suggested(path="Settles one"), "shared_resolution_target") == ["Answers", "Several"]
        none = await side.suggested(path="None")
        assert of(none, "shared_open_question") == of(none, "shared_resolution_target") == []
        silence(side, 15)
        silence(side, 12)
        assert of(await side.suggested(path="Several", limit=50), "shared_open_question") == ["Asks too and answers", "Asks too", "One"]
        assert of(await side.suggested(path="Settles one"), "shared_resolution_target") == ["Several"]
        silence(side, 2)
        assert of(await side.suggested(path="Settles one"), "shared_resolution_target") == []

    run(side, scenario)


def test_more_shared_answers_than_a_call_reads_are_cut_as_python_cuts_them(side):
    """The rows of one page stand in the order of its units' names, and the units without a name come first."""
    notes, answer = side.notes, "answers: [[Tar kettle]]"
    many = "".join(unit("Claim", f"It holds {at} litres.", f"c-{at}" if at % 40 == 0 else None, answer) for at in range(206))
    pages = {
        f"{notes}/Tar kettle.md": page(1, "Tar kettle"),
        f"{notes}/One.md": old(10, "One", unit("Claim", "It holds.", None, answer)),
        f"{notes}/Many.md": page(11, "Many", many),
    }

    async def scenario():
        await side.fill(pages)
        shared = [held for held in await side.suggested(path="One", limit=50) if held["method"] == "shared_resolution_target"]
        assert [held["evidence"]["shared_targets"] for held in shared] == [200]

    run(side, scenario)


# --- A page: the nearest ones by their vectors ------------------------------------------------


NEAREST = "embedding_proximity"


def slip(at: int, *paragraphs: str, make=page, **front) -> str:
    """A page of words that the small encoder knows. The number in its title keeps its vectors apart from the others'."""
    return make(at, f"{WORDS[at % len(WORDS)]} {at}", "\n\n".join(paragraphs), **front)


def words(at: int, most: int = 6) -> str:
    return " ".join(WORDS[(at * step + step * step) % len(WORDS)] for step in range(1, most + 1)) + f" {at}"


def test_the_nearest_pages_by_vectors_are_pythons(near):
    side, notes = near, near.notes
    sources = f"{side.base}Sources/Articles"
    pages = {
        **{f"{notes}/Slip {at}.md": slip(at, words(at), words(at + 3, 4)) for at in range(1, 15)},
        f"{sources}/Plan 20.md": slip(20, words(20), type="source"),
        f"{notes}/One.md": slip(30, words(30), make=old),
        f"{notes}/Several.md": slip(31, words(2), words(33), words(20), words(20), "[[Slip 2]]", make=old),
        f"{notes}/Only a title.md": "---\ntype: insight\nstatus: archived\ntitle: kelp 32\n---\n",
        f"{notes}/No title.md": f"---\ntype: insight\nstatus: archived\n---\n{words(34)}",
        f"{notes}/harbor 40.md": "",
        f"{notes}/Long.md": slip(35, " ".join(["kelp"] * 351), make=old),
        f"{notes}/Wide.md": slip(36, " ".join(["lantern"] * 90), make=old),
        f"{notes}/Current.md": slip(37, words(37)),
    }

    async def scenario():
        await side.fill(pages)
        await embedded(side.root)
        assert embeddings._MODEL is not None
        several = await side.suggested(path=f"{notes}/Several.md", limit=50)
        found = [held["evidence"]["cosine"] for held in several if held["method"] == NEAREST]
        assert len(found) > 10 and found == sorted(found, reverse=True) and found[0] > found[-1]
        # The same pair stays with two methods.
        assert {("Slip 2", "wikilink"), ("Slip 2", NEAREST)} <= set(pairs(several))
        assert "Plan 20" in of(several, NEAREST) and "Several" not in of(several, NEAREST)
        for name in ("One", "Only a title", "No title", "harbor 40"):
            assert len(of(await side.suggested(path=f"{notes}/{name}.md", limit=50), NEAREST)) >= 5
        for limit in (0, 1):
            assert len(await side.suggested(path=f"{notes}/One.md", limit=limit)) == limit
        # A page with a paragraph that the index cuts is compared with nothing.
        assert await side.suggested(path=f"{notes}/Long.md") == []
        # This page's text may be longer than the encoder reads.
        await side.goes_back("vector_lane", path=f"{notes}/Wide.md")
        await side.goes_back("not_ported", path=f"{notes}/Current.md")
        silence(side, 20)
        assert "Plan 20" not in of(await side.suggested(path=f"{notes}/Several.md", limit=50), NEAREST)

    run(side, scenario)


def test_vectors_that_do_not_cover_the_page_go_back(near, monkeypatch):
    side, notes = near, near.notes
    pages = {f"{notes}/Slip {at}.md": slip(at, words(at)) for at in range(1, 5)}
    twins = {f"{notes}/Twin {name}.md": slip(9, words(9)) for name in "ab"}
    pages |= {f"{notes}/One.md": slip(30, words(30), make=old), f"{notes}/Two.md": slip(31, words(31), make=old)}

    def vectors(sql: str, *values) -> None:
        with closing(sqlite3.connect(index_paths.sidecar_path(side.root))) as held, held:
            assert held.execute(sql, values).rowcount

    async def scenario():
        await side.fill(pages)
        await embedded(side.root)
        assert of(await side.suggested(path=f"{notes}/One.md"), NEAREST)
        with monkeypatch.context() as patch:
            patch.setattr(embeddings, "_MODEL", None)
            await side.goes_back("vector_lane", path=f"{notes}/One.md")
            patch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
            assert await side.suggested(path=f"{notes}/One.md") == []
        # The door did not name the vectors.
        await side.refused("vector_lane", frame={"store": lambda store: store}, operation=SUGGEST, path=f"{notes}/One.md")
        await side.fill({f"{notes}/Late.md": slip(8, words(8))})
        reply = await side.ask({"operation": SUGGEST, "path": "One"})
        # The server embeds on a thread of its own, so the vectors may have caught up already.
        assert reply.reason in (None, "vectors_behind")
        await embedded(side.root)
        assert "Late" in of(await side.suggested(path=f"{notes}/One.md"), NEAREST)
        # Two pages with one text score alike, and nothing but the rounding of a sum says which one Python has first.
        await side.fill(twins)
        await embedded(side.root)
        await side.goes_back("vector_lane", path=f"{notes}/One.md")
        vectors("UPDATE store_page_vectors SET owed = 1 WHERE file_path = ?", f"{notes}/Slip 1.md")
        await side.goes_back("vectors_behind", path=f"{notes}/One.md")
        vectors("UPDATE store_page_vectors SET owed = 0 WHERE file_path = ?", f"{notes}/Slip 1.md")
        vectors("DELETE FROM chunks WHERE file_path = ?", f"{notes}/Two.md")
        await side.goes_back("vectors_behind", path=f"{notes}/Two.md")

    run(side, scenario)


# --- The makers together, and what goes back -------------------------------------------------


def test_a_plain_link_beside_a_relation_with_a_meaning_is_left_out(side):
    notes = side.notes
    pages = {
        f"{notes}/{name}.md": page(at, name) for at, name in enumerate(("Tar kettle", "Rope walk", "Awl", "Anvil"), 1)
    } | {
        f"{notes}/Bench.md": page(5, "Bench", "## Relations\n\n- refines [[One]]\n"),
        f"{notes}/Stool.md": page(6, "Stool", "## Relations\n\n- relates_to [[One]]\n"),
        f"{notes}/One.md": old(10, "One", "[[Tar kettle]] [[Rope walk]] [[Awl]] [[Bench]] [[Stool]] [[Anvil]]\n\n"
                               + unit("Claim", "It holds.", "c-1", "supports: [[Anvil]]")
                               + "## Relations\n\n- supports [[Tar kettle]]\n- relates_to [[Rope walk]]\n"),
    }

    async def scenario():
        await side.fill(pages)
        found = await side.suggested(path="One", limit=50)
        assert set(of(found, "wikilink")).isdisjoint({"Tar kettle", "Bench"})
        assert {"Rope walk", "Awl", "Stool"} <= set(of(found, "wikilink"))
        assert ("Anvil", "unit_relation_lift") in pairs(found)
        # The page itself, when it is replaced.
        silence(side, 10)
        assert await side.suggested(path="One") == []

    run(side, scenario)


def test_a_page_that_the_relation_queue_can_hold_goes_back(side):
    notes = side.notes
    # Without ids: the queue confirms a page that has one only by an index that this test does not make.
    pages = {f"{notes}/{name}.md": page(None, name) for name in ("Tar kettle", "Rope walk")} | {
        f"{notes}/{name}.md": page(None, name, "[[Tar kettle]]")
        for name in ("Open", "Dismissed", "Accepted", "Changed")
    } | {
        f"{notes}/Alone.md": page(20, "Alone"),
        f"{notes}/Draft.md": page(21, "Draft", "[[Tar kettle]]", status="draft"),
        f"{notes}/Shut.md": page(22, "Shut", "[[Tar kettle]]", status="superseded"),
    }

    async def scenario():
        await side.fill(pages)
        for name in ("Dismissed", "Changed"):
            [candidate] = (await side.oracle({"operation": SUGGEST, "path": name}))["candidates"]
            review = candidate["review"]
            store = review_state.ReviewStateStore(side.root)
            await asyncio.to_thread(store.apply, relation_queue.parse_relation_review_ref(review["ref"]),
                                    review["fingerprint"], action="dismiss")
        await side.fill({
            f"{notes}/Accepted.md": page(None, "Accepted", "[[Tar kettle]]\n\n## Relations\n\n- supports [[Tar kettle]]\n"),
            f"{notes}/Changed.md": page(None, "Changed", "Now other words. [[Tar kettle]]"),
        })
        shown = {}
        for name in ("Open", "Dismissed", "Changed"):
            await side.goes_back("not_ported", path=name)
            [candidate] = (await side.oracle({"operation": SUGGEST, "path": name}))["candidates"]
            shown[name] = "review" in candidate
        assert shown == {"Open": True, "Dismissed": False, "Changed": True}
        # The accepted one is a relation of the page now, so nothing is left to propose. The queue is not asked then.
        for name in ("Accepted", "Alone"):
            assert await side.suggested(path=name) == []
        assert await side.suggested(path="Open", limit=0) == []
        for name in ("Shut", "Draft"):
            assert len(await side.suggested(path=name)) == 1

    run(side, scenario)


def test_each_way_to_name_the_page_is_pythons_or_goes_back(side):
    notes = side.notes
    pages = {
        f"{notes}/Caf\u00e9 walk.md": old(1, "Caf\u00e9 walk", "[[Tar kettle]]"),
        f"{notes}/Tar kettle.md": page(2, "Tar kettle"),
    }
    short = notes.removeprefix(side.base)
    served = [f"{notes}/Caf\u00e9 walk.md", f"{notes}/Caf\u00e9 walk", f"{short}/Caf\u00e9 walk", "Caf\u00e9 walk"]
    # A name that no page has gives nothing in Python, and the engine says so only when no page can be meant.
    nothing = [f"{notes}/caf\u00e9 walk.md", f"{notes}/Caf\u00e9 walk.MD", f"{notes}/Caf\u00e9 walk.md.md"]
    back = dict.fromkeys([
        page_id(1), f"{notes}/cafe\u0301 walk.md", f"{notes}/Cafe\u0301 walk.md", f"{notes}/", f"/{notes}/Caf\u00e9 walk.md",
        f"{notes}/../Caf\u00e9 walk.md", f" {notes}/Caf\u00e9 walk.md ",
    ], "name_unresolved")

    async def scenario():
        await side.fill(pages)
        for name in served:
            assert len(await side.suggested(path=name)) == 1, name
        for name in nothing:
            assert await side.suggested(path=name) == []
        for name, reason in back.items():
            await side.goes_back(reason, path=name)

    run(side, scenario)


def test_a_policy_a_graph_that_is_behind_and_a_link_on_the_way_go_back(side, tmp_path):
    notes = side.notes
    pages = {
        f"{notes}/Tar kettle.md": page(2, "Tar kettle"), f"{notes}/Awl.md": page(3, "Awl"),
        f"{notes}/One.md": old(10, "One", "[[Tar kettle]]"), f"{notes}/Two.md": old(11, "Two", "[[Awl]]"),
        f"{notes}/Far/Three.md": old(12, "Three"), f"{notes}/Long.md": old(13, "Long", "[[Tar kettle]] " * 4000),
    }
    vault = Path(side.root)
    policies = vault / side.base / "_Governance/policies"

    async def scenario():
        await side.fill(pages)
        assert len(await side.suggested(path="One")) == len(await side.suggested(path="Two")) == 1
        assert await side.suggested(path="Three") == []
        os.link(vault / notes / "Awl.md", tmp_path / "second name")
        await side.goes_back("vault_layout", path="Two")
        (vault / notes / "Far").rename(tmp_path / "Far")
        (vault / notes / "Far").symlink_to(tmp_path / "Far", target_is_directory=True)
        await side.goes_back("vault_layout", path=f"{notes}/Far/Three.md")

        # A policy that comes while the call runs. The first calls say how long the engine takes.
        began, late = [], []

        async def timed(then=lambda: None) -> tuple[float, object]:
            def last(held: dict) -> dict:
                state = side.state(held)
                began.append(time.monotonic())
                then()
                return state
            reply = await side.ask({"operation": SUGGEST, "path": "Long"}, state=last)
            return time.monotonic() - began[-1], reply
        takes = min([(await timed())[0] for _ in range(3)])
        assert takes > 0.05, takes

        def soon() -> None:
            late.append(threading.Timer(takes / 2, policies.mkdir, kwargs={"parents": True}))
            late[0].start()
        reply = (await timed(soon))[1]
        late[0].join()
        assert (reply.status, reply.reason) == ("not_served", "governance")
        await side.goes_back("governance", path="One")
        policies.rmdir()
        assert len(await side.suggested(path="One")) == 1
        fail_derivation(side, f"{notes}/Tar kettle.md")
        reply = await side.ask({"operation": SUGGEST, "path": "One"})
        assert reply.reason == "derivation_behind"

    run(side, scenario)


def test_a_mounted_folder_goes_back(side, request):
    if not mounted(request):
        return
    folder = Path(side.root) / side.notes / "Far"

    async def scenario():
        await side.fill({f"{side.notes}/Far/One.md": old(1, "One")})
        assert await side.suggested(path="One") == []
        subprocess.run(["mount", "--bind", folder, folder], check=True)
        try:
            await side.goes_back("vault_layout", path="One")
        finally:
            subprocess.run(["umount", "-l", folder], check=True)

    run(side, scenario)


def test_only_the_owner_is_served(side):
    async def scenario():
        await side.fill({f"{side.notes}/Rope walk.md": page(1, "Rope walk")})
        await side.suggested(draft_body="[[Rope walk]]")
        for change in ({"is_owner": False}, {"unrestricted": False}):
            other = {"principal": lambda held, change=change: {**held, **change}}
            reason = "not_owner" if "is_owner" in change else "connector_boundary"
            await side.goes_back(reason, frame=other, draft_body="[[Rope walk]]")

    run(side, scenario)
