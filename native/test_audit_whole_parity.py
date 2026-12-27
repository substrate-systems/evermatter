"""Compare the engine's whole audit with Python's: every category in one call.

Python is the oracle: ``commands.op_audit`` on the same vault. A reply must be the same text, with the keys in Python's
order at every depth. Every case that the engine leaves to Python names the reason, and each test counts what the engine
served, so a test that compares nothing fails.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import itertools
import json
import os
import random
import sys
import time
import unicodedata
from contextlib import closing
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests", REPOSITORY / "benchmarks"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
from read_conformance import drawn_audit_whole  # noqa: E402
from read_conformance.drawn_reviews import KINDS  # noqa: E402
from test_audit_contradictions_parity import near, plant  # noqa: E402
from test_audit_dates_parity import (  # noqa: E402
    ago,
    dated,
    decided,
    recap,
    recap_path,
    trial,
    underived,
    unit,
)
from test_audit_fields_parity import registry_file  # noqa: E402
from test_audit_indexes_parity import (  # noqa: E402
    REGISTER,
    pack,
    settled,
    sidecars,
)
from test_audit_links_parity import IDS, entity, page, receipt, slip  # noqa: E402
from test_audit_outcomes_parity import (  # noqa: E402
    OPEN,
    claimed,
    diagnosis,
    event,
    events,
    fault,
    faults,
    plan,
    sight,
)
from test_audit_pages_parity import ask, grown  # noqa: E402
from test_audit_recurring_parity import (  # noqa: E402
    Recurring,
    method,
    pending,
    shelf,
    telling,
    tried,
)
from test_drawn_audit import originals  # noqa: E402
from test_governance_bridges import _write_bridge_fixture  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    landed,
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_recall_parity import indexed  # noqa: E402
from test_review_parity import LAYOUTS, held_at  # noqa: E402
from test_search_parity import serving  # noqa: E402
from test_vector_search_parity import embedded  # noqa: E402

from evermatter import (  # noqa: E402
    access,
    audit,
    due_state,
    init,
    original_fixity,
    page_lineage,
    planning,
    read_door_search,
    read_engine_audit_contradictions_state,
    read_engine_audit_dates_state,
    read_engine_audit_state,
    read_engine_client,
    readiness,
    records,
    relation_census,
    source_corrections,
    vault,
)
from evermatter.collection_store import served_import  # noqa: E402
from evermatter.domain_packs import record  # noqa: E402
from evermatter.governance import policy, receipts  # noqa: E402
from evermatter.vault_store import derivation, name_advice, projector  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# As in `test_review_parity`: held by the module, the shared fixtures isolate its tests with and without `-p conftest`.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

ALL = tuple(audit.ALL_CATEGORIES)
GROUPS = drawn_audit_whole.GROUPS
#: What finds something only where a collection is, and what only where a policy is.
OF_COLLECTIONS = {"unreflected_outcomes", "unreflected_observations", "recurring_outcomes", "collection_view_corrections"}
OF_POLICY = {"bridge_review"}
#: A refusal that ends by itself while the service runs.
PASSING = {"warming", "busy", "store_closed", "identity_mismatch", "deadline"}


#: The vectors of a call that asks for the contradictions need more memory than the engine of the other tests has.
WIDE = pytest.mark.parametrize("engine", [256 << 20], indirect=True, ids=["256MiB"])


class Whole(Recurring):
    """One vault with the engine open on it, whose frame a door would build for a call of any categories."""

    #: Whether the frame has the parts that the table of the drawers names, which know no categories of a call.
    tabled = False

    def frame(self, categories: object = None) -> dict:
        frame = owner_frame(self.root)
        frame["digests"]["governance"] = read_engine_client.governance_digest(self.root)
        named = categories if isinstance(categories, list) and not self.tabled else None
        with self.budget():
            state = frame["state"]["audit"] = read_engine_audit_state.audit_frame_state(self.root, named)
        files = read_engine_audit_state.granted_files(state)
        if read_engine_audit_state.searches(named, state):
            frame["state"]["search"], more = read_door_search.frame_state(self.root)
            files += more
        if self.tabled:
            parts = KINDS["audit_whole"].state.items()
            frame["state"] |= {part: getattr(importlib.import_module(module), function)(self.root) for part, (module, function) in parts}
        folder = Path(frame["store"]["root"])
        for name in files:
            if (folder / name).is_file():
                frame["store"]["files"][name] = read_engine_client.file_identity(folder / name)
        return json.loads(json.dumps(frame))

    async def told_by(self, args: dict) -> tuple[str | None, str]:
        """Why the engine leaves the call to Python, or None where both replies are the same text, and Python's reply."""
        for attempt in range(40):
            oracle = await asyncio.to_thread(self.python, args)
            served = await asyncio.to_thread(self.ask, args)
            if served.status == "served" and json.dumps(served.reply, ensure_ascii=False) == oracle:
                self.recorded = {record["path"] for record in served.records}
                self.told["served"] += 1
                return None, oracle
            if served.status != "served" and served.reason not in PASSING:
                self.told[served.reason] += 1
                return served.reason, oracle
            # The service can work on the vault between the two calls. A difference that stays is one of the replies.
            if served.status == "served" and attempt >= 3:
                break
            await asyncio.sleep(0.2)
        assert served.status == "served", (args, served.reason)
        assert json.dumps(served.reply, ensure_ascii=False, indent=1) == json.dumps(json.loads(oracle), ensure_ascii=False, indent=1), args
        raise AssertionError(args)

    async def left_unasked(self, args: dict, reason: str, **change) -> None:
        """The engine leaves the call for this reason. Python is not asked: it has no reply, or another one each time."""
        answer = await asyncio.to_thread(lambda: self.ask(args, **change))
        assert (answer.status, answer.reason) == ("not_served", reason), (args, answer)
        self.told[reason] += 1


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    """A vault whose pages have vectors, some of them the ones that they name."""
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_CONTRADICTION_FLOOR", "0.5")
    # Without a pass over the originals Python says "unknown", and the engine leaves that to it.
    monkeypatch.delenv("EVERMATTER_DISABLE_ORIGINAL_FIXITY", raising=False)
    # As in `test_audit_outcomes_parity`.
    for module in (records, planning):
        monkeypatch.setattr(module, "require_store_storage", lambda _manifest: None, raising=False)
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        plant(tmp_path / "model", monkeypatch)
        readiness.reset()
        try:
            yield Whole(root, engine_client, LAYOUTS[request.param])
        finally:
            readiness.reset()


# --- A vault for every category --------------------------------------------------------------


def shown(title: str, at: int) -> str:
    """One of the Sources that name the same address with another text."""
    return slip(title, f"# {title}\n\n## Capture\n\nThe tide is {title}.\n", captured="2026-01-02", url="https://harbour.example/tide", evermatter_id=IDS[at])


def everything(side: Whole) -> dict[str, str]:
    """Pages about tools, books, plants and places, with something for each check that reads pages."""
    claims = {f"Claims/{name}.md": near(name, vector) for name, vector in (("Plane", "v0x4096"), ("Chisel", "v0x3300"), ("Rasp", "v0x2600"))}
    doubt = {"state": "conflict", "claimed_dois": ["10.1000/a"], "declared_dois": ["10.1000/b"], "printed_dois": ["10.1000/b"]}
    person = {"type": "entity", "entity_type": "person", "relationship": "colleague"}
    told = telling("Bought at [[Zelkova Press]].", "[[Zelkova Press]] and [[Zelkova Press]].", "[[Aspen Yard]]", "Oak.")
    return claims | told | shelf() | {
        "index.md": "- Sources: 99\n- Notes: 5\n",
        "Entities/Tools/Awl.md": entity("Awl"), "Entities/People/Miller.md": page("A miller", "", **person),
        "Entities/Organizations/Quay mill.md": entity("Quay mill", entity_type="organization", self=True),
        "Entities/Organizations/Elm press.md": entity("Elm press", entity_type="organization", self=True),
        "Entities/Concepts/Oak.md": entity("Oak", "# Oak\n\n## Traits\n\n- Oak is hard.\n", entity_type="concept"),
        "Shelf/Oak.md": page("Oak", "See [[No such plant]] and [[Awl.pdf]].", tags=["Hand Saw", "hand_saw"], project="no-such-project"),
        "Shelf/Ash.md": page("Ash", "Ash bends.", tags=["hand-saw"], sources=["[[Lost book]]"]),
        "Shelf/Elm.md": page("Elm", "Old.", status="superseded", superseded_by="[[No heir]]"),
        "Shelf/Fern.md": page("Fern", "A fern.", type="gadget", status="whirling"), "Shelf/Moss.md": page("Moss", "Damp.", type="pattern", project="work"),
        "Shelf/Willow.md": page("Willow", "It bends.", updated="2020-01-02"), "Shelf/Taken.md": page("Taken", "No identity."),
        "Bench/Lathe.md": page("Lathe", "Moved.", exomem_id=IDS[11], **{page_lineage.LINEAGE_FIELD: [{"path": side.path("Shelf/Taken.md")}]}),
        "Shelf/Tide rule.md": page("Tide rule", "- [rule] Check the tide. ^tide\n- [rule] Dry the ropes. ^ropes\n", exomem_id=IDS[10]),
        "Shelf/Refers.md": page("Refers", "![[Tide rule#^tide]]\n"),
        "Sources/Notes/Low.md": shown("low", 1), "Sources/Notes/High.md": shown("high", 2),
        "Sources/Notes/Card.md": slip("Card", evidence_file=side.path("Sources/Notes/gone.pdf")),
        "Sources/Notes/Aside.md": slip("Aside", captured="2026-03-04", custody_only=True, evermatter_id=IDS[3]),
        "Sources/Notes/Named.md": slip("Named", captured="2026-05-04", ingested_into=["[[Shelf/Elm]]", "[[No page]]"]),
        "Sources/Notes/Aside too.md": slip("Aside too", custody_only=True),
        "Sources/Papers/Zebra wood.md": slip("Zebra", exomem_id=IDS[4], identity_check=doubt),
        "Sources/Notes/Corrected.md": slip("Corrected", exomem_id=IDS[5]), "Evidence/Shelf/plan.pdf.md": sidecars()[2],
        "Notes/Glue.md": trial(ago(50), "3"), "Notes/Varnish.md": dated(unit("Prediction", f"check_by: {ago(5)}")),
        "Notes/Wax.md": dated(unit("Open question", text="Does the wax hold?"), front=f"type: insight\ncreated: {ago(40)}"),
        recap_path(1, 1): recap(body=decided("Oak")), "Skills/saw/SKILL.md": "---\nname: saw\n---\n\nCut.\n",
        "Notes/Zinc.md": grown(14, "project: garden", "updated: 2026-02-03", title="A renamed bench"),
        "Notes/Zinc rust.md": diagnosis("Zinc rust", number=0xE1), "Notes/Failures/Went dark.md": sight("Lamp went dark", 1),
        "Notes/Experiments/Kept.md": tried(method(), title="Kept"), "Notes/Experiments/Late.md": tried(pending(), title="Late"),
        "Garden/hand-tools/A.md": page("A", "One."), "Garden/hand_tools/B.md": page("B", "Two."),
    }


def logged(side: Whole) -> str:
    """The log with one operation that added relations of the general kind."""
    ends = {"source": "a", "target": "b", "source_path": side.path("Shelf/Oak.md"), "target_path": side.path("Shelf/Ash.md")}
    added = [{"identity": f"1-{at}", **ends, "relation": "relates_to", "origin": "markdown_relation", "generic": at < 6, "endpoint_class": "note_to_entity",
              "reason": None, "reason_recorded": False} for at in range(7)]
    value = {"version": 1, "operation_id": "op-1", "server_at": (dt.datetime.now(dt.UTC) - dt.timedelta(days=2)).isoformat(), "path": side.path("Shelf/Oak.md"),
             "after_hash": "0", "added_edges": added, "identity_coverage": {"unavailable_facts": 0}}
    return f"# Log\n\nWhat was done.\n\n---\n\n## [2031-05-03] edit | Shelf/Oak\n\nWhy: a word.\n\n```exomem-operation-v1\n{json.dumps(value, sort_keys=True)}\n```\n"


def damaged_chain(root: Path) -> None:
    """A chain of receipts whose file lost a word."""
    for second in range(3):
        receipts.append_event(root, timestamp=f"2001-01-02T03:04:{second:02d}Z", event_type="disclosure", payload={"outcomes": [{"ref": "Notes/one", "size": second}]})
    first = next(receipts._events_root(root).glob("*/2001-01.jsonl"))
    first.write_bytes(first.read_bytes().replace(b'"size":1', b'"size":7'))


async def collections(side: Whole) -> str:
    """A plan whose item an event joined, a fault that came again, pages that a register declares, and a register of tools.
    Returns the manifest of the last one."""
    await side.create(plan(), {**OPEN, "title": "Zinc bucket"})
    await side.create(events(), event("Zinc bucket"))
    rust = side.path("Notes/Zinc rust.md")
    await side.create(faults(), *(fault(name, day, rust) for name, day in (("one", 9), ("two", 2), ("three", 4))))
    await side.create(claimed())
    return await side.create(REGISTER, {"tool": "plane"})


def noted(side: Whole, kept: str | None) -> None:
    """The rows of the store that no command of this test writes."""
    if kept is not None:
        [(cid, metadata)] = side.sql("SELECT collection_id, governance_json FROM items WHERE collection_id IN "
                                     "(SELECT collection_id FROM collections WHERE manifest_path = ?)", kept)
        side.sql("INSERT INTO held_candidates(held_id,collection_id,kind,code,candidate_json,view_path,governance_json,governance_hash) VALUES (?,?,?,?,?,?,?,'')",
                 "held-a", cid, "view-correction", "VIEW_CONFLICT", '{"action":"view-edit","item_key":null}', kept.replace("_collection.md", "Items/Plane.md"), metadata)
    side.sql("INSERT INTO store_meta(key,value) VALUES (?,?)", f"{served_import.GAP}:bench:1", json.dumps({"paths": [side.path("Records/Bench/Held/d.md")]}))
    side.sql("DELETE FROM graph_nodes WHERE node_key = ?", f"file:{side.path('Shelf/Fern.md')}")

    def advise(writer) -> None:
        with writer.handle.transaction() as tx:
            row = {"path": side.path("Garden/hand_tools/B.md"), "kind": "folder", "suggested": side.path("Garden"), "term": "Garten"}
            tx.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", (f"{name_advice.KEY_PREFIX}000", json.dumps(row)))
    projector.store_thread_runner(side.root, operation="test_name_advice")(advise)


async def ready(side: Whole) -> None:
    """The service made each file beside the store that a check reads."""
    await settled(side)
    await asyncio.to_thread(due_state.reconcile, side.root)
    await embedded(side.root)
    await asyncio.to_thread(indexed, side.root)
    await asyncio.to_thread(passed, side.root)


def passed(root: Path) -> None:
    """The table of the originals as a pass leaves it in which every one was right."""
    with closing(original_fixity._connect(root)) as table, table:
        original_fixity._set_meta(table, pass_at=time.time(), walk_at=time.time())


async def filled(side: Whole, tmp_path: Path, monkeypatch, *, with_collections: bool) -> None:
    """Make a vault in which each category finds something, but the review of bridges, which needs a policy, and without
    collections those that read one."""
    now = dt.datetime.now(dt.UTC)
    # The share of the relations ends with the moment of the call.
    monkeypatch.setattr(relation_census, "_cohort_now", lambda: now)
    logs = tmp_path / "usage"
    logs.mkdir()
    monkeypatch.setattr(audit, "_RELEVANCE_LOGS_DIR", logs)
    monkeypatch.setattr(audit, "_RELEVANCE_GOLDEN", tmp_path / "golden.yaml")
    monkeypatch.delenv("EVERMATTER_DISABLE_RELEVANCE_CHECK", raising=False)
    await side.write(everything(side))
    registry = registry_file(side, "project-keys.yaml")
    text = (side.root / side.path(registry)).read_text(encoding="utf-8")
    rows = "".join(f"  {name}: {{folder: {name.title()}, category: work, repositories: [github.com/shelf/kit]}}\n" for name in ("quay", "alder"))
    await side.write({registry: text.replace("projects:\n", f"projects:\n{rows}", 1), "log.md": logged(side),
                      "Shelf/Tide rule.md": page("Tide rule", "- [rule] Dry the ropes. ^ropes\n", exomem_id=IDS[10])})
    # An import wants the folder of the vault as it was, and at the root layout each new folder changes that one.
    await settled(side)
    kept = await collections(side) if with_collections else None
    await settled(side)
    await asyncio.to_thread(noted, side, kept)
    pack(side, "tools", [{"id": "zinc", "disposition": "created", "kind": "skill", "target": side.path("Skills/plane/SKILL.md"),
                          "held": {"reason": "edited_by_you", "proposed": {}}}])
    receipt(side, IDS[5], IDS[9], "Sources/Notes/Gone.md")
    damaged_chain(side.root)
    ask(side, "Notes/Zinc.md")
    oak, moment = side.path("Shelf/Oak.md"), dt.datetime.now(dt.UTC).replace(tzinfo=None, microsecond=0)
    entries = {"queries.jsonl": {"ts": (moment - dt.timedelta(minutes=5)).isoformat(), "query": "which oak", "top_k": [{"path": oak}]},
               "writes.jsonl": {"ts": moment.isoformat(), "tool": "note", "cited_sources": [oak]}}
    for name, entry in entries.items():
        (logs / name).write_text(json.dumps(entry) + "\n", encoding="utf-8")
    await ready(side)
    await asyncio.to_thread(originals, side.root)


def names_of(text: str) -> set[str]:
    return {finding["category"] for finding in json.loads(text)["findings"]}


async def served(side: Whole, args: dict) -> dict:
    """Python's reply, which the engine gave too."""
    refusal, oracle = await side.told_by(args)
    assert refusal is None, (args, refusal)
    return json.loads(oracle)


def test_the_groups_of_the_checks_hold_every_category():
    assert sorted(name for group in GROUPS for name in group) == sorted(ALL)
    assert not (set(ALL) & {name for name in audit.OPTIONAL_CATEGORIES if name.startswith("semantic_")})


@WIDE
def test_every_check_in_one_call_is_python_s_own_reply(side, monkeypatch, tmp_path):
    async def scenario():
        async with serving():
            await filled(side, tmp_path, monkeypatch, with_collections=False)
            refusal, whole = await side.told_by({})
            assert refusal is None, refusal
            assert names_of(whole) == set(ALL) - OF_COLLECTIONS - OF_POLICY
            # Each page that a check read has a record, also one that no finding names.
            stored = {path for (path,) in side.sql("SELECT path FROM store_pages WHERE path LIKE ?", f"{side.path('Shelf')}/%")}
            assert stored and stored <= side.recorded and {finding["path"] for finding in json.loads(whole)["findings"] if finding["path"].endswith("Oak.md")} <= side.recorded
            for args in ({"categories": []}, {"categories": None}, {"categories": list(ALL)}, {"categories": list(reversed(ALL))}, {"categories": [*ALL, ALL[0]]}):
                assert names_of(json.dumps(await served(side, args))) == names_of(whole)
            for detail in ("actionable", "full"):
                for limit in (0, 1, audit.MAX_LEGACY_SAMPLE_LIMIT):
                    assert (await served(side, {"detail": detail, "legacy_sample_limit": limit}))["detail"] == detail
            side.seconds = 60.0
            coverage = (await served(side, {}))["meta"]["coverage"]
            # The names stand as the stages end, and not in the order of the call.
            completed, partial = coverage["completed_categories"], {audit.RELATION_GENERIC_SHARE_CATEGORY}
            assert sorted({*completed, *partial}) == coverage["requested_categories"] == sorted(ALL) and completed != sorted(completed)
            assert partial.isdisjoint(completed) and coverage["complete"] is False and coverage["corpus_complete"] is True
            await served(side, {"categories": [], "detail": "full"})

    asyncio.run(scenario())
    assert side.told == {"served": 14}


@WIDE
@pytest.mark.parametrize("budgeted", [False, True], ids=["plain", "budgeted"])
def test_each_check_alone_and_beside_one_of_another_group(side, monkeypatch, tmp_path, budgeted):
    chance = random.Random(20260301 + budgeted)

    async def scenario():
        async with serving():
            await filled(side, tmp_path, monkeypatch, with_collections=False)
            side.seconds = 60.0 if budgeted else None
            for name in ALL:
                found = {finding["category"] for finding in (await served(side, {"categories": [name]}))["findings"]}
                assert found == ({name} - OF_COLLECTIONS - OF_POLICY), name
            for _ in range(40):
                pair = [chance.choice(group) for group in chance.sample(GROUPS, 2)]
                args = {"categories": pair, "detail": chance.choice(["actionable", "full"]), "legacy_sample_limit": chance.choice([0, 1, audit.MAX_LEGACY_SAMPLE_LIMIT])}
                assert (await served(side, args))["detail"] == args["detail"]

    asyncio.run(scenario())
    assert side.told == {"served": len(ALL) + 40}


#: What a vault with the page of a collection on its disk sends back: Python admits such a page by its whole grammar. The
#: first two read a collection to say whether one of its rows still has the name of a link.
BY_A_COLLECTION = {name: "page_unported" for name in ("broken_wikilink", "forward_reference", "embedding_drift", "graph_drift", "semantic_recall_isolation")}


@WIDE
def test_a_vault_with_collections_goes_back_by_the_checks_that_need_their_grammar(side, monkeypatch, tmp_path):
    async def scenario():
        async with serving():
            await filled(side, tmp_path, monkeypatch, with_collections=True)
            refusal, whole = await side.told_by({})
            assert names_of(whole) == set(ALL) - OF_POLICY and refusal == "page_unported"
            told = {name: (await side.told_by({"categories": [name]}))[0] for name in ALL}
            assert {name: refusal for name, refusal in told.items() if refusal} == BY_A_COLLECTION
            others = [name for name in ALL if name not in BY_A_COLLECTION]
            for detail in ("actionable", "full"):
                reply = await served(side, {"categories": others, "detail": detail})
                assert {finding["category"] for finding in reply["findings"]} == set(others) - OF_POLICY

    asyncio.run(scenario())
    assert side.told == {"served": len(ALL) - len(BY_A_COLLECTION) + 2, "page_unported": len(BY_A_COLLECTION) + 1}


@WIDE
@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_a_vault_with_a_policy_goes_back_and_python_reviews_its_bridge(side):
    async def scenario():
        async with serving():
            await ready(side)
            await served(side, {})
            await asyncio.to_thread(_write_bridge_fixture, side.root, approval=True, review="2020-01-01")
            for args in ({}, {"categories": ["bridge_review"]}):
                refusal, reply = await side.told_by(args)
                assert refusal == "governance" and "bridge_review" in names_of(reply)

    asyncio.run(scenario())
    assert side.told == {"served": 1, "governance": 2}


def sound(side: Whole) -> dict[str, str]:
    """Pages with which nothing is wrong."""
    dates = {"created": "2026-02-03", "updated": dt.date.today().isoformat(), "status": "active", "tags": ["wood"]}
    source = slip("Bench book", "# Source: Bench book\n\n## Capture\n\nOak bends little. See [[Shelf/Plane]].\n", captured="2026-02-03", tags=["wood"],
                  ingested_into=[f"[[{side.path('Shelf/Plane').removesuffix('.md')}]]"])
    return {
        "Shelf/Plane.md": page("Plane", "# Plane\n\nA plane smooths oak, as [[Shelf/Saw]] cannot.\n", type="insight", sources=[f"[[{side.path('Sources/Books/Bench book').removesuffix('.md')}]]"], **dates),
        "Shelf/Saw.md": page("Saw", "# Saw\n\nA saw cuts oak before [[Shelf/Plane]].\n", type="insight", sources=[f"[[{side.path('Sources/Books/Bench book').removesuffix('.md')}]]"], **dates),
        "Sources/Books/Bench book.md": source,
    }


@WIDE
def test_an_empty_vault_and_one_where_nothing_is_wrong(side):
    async def scenario():
        async with serving():
            await ready(side)
            for made in (False, True):
                if made:
                    counted = (side.root / side.path("index.md")).read_text(encoding="utf-8").replace("Sources: 0", "Sources: 1")
                    await side.write(sound(side) | {"index.md": counted})
                    await settled(side)
                    for path in sound(side):
                        # The vectors are newer than the files.
                        os.utime(side.root / side.path(path), (time.time() - 60,) * 2)
                    await ready(side)
                for seconds in (None, 60.0):
                    side.seconds = seconds
                    for args in ({}, {"categories": [], "detail": "full"}):
                        reply = await served(side, args)
                        assert reply["findings"] == [] and reply["summary"] == {}, reply["findings"]
                assert (side.path("Shelf/Saw.md") in side.recorded) is made

    asyncio.run(scenario())
    assert side.told == {"served": 8}


# --- What a call can meet ---------------------------------------------------------------------


@WIDE
def test_a_name_that_python_does_not_know_and_a_presentation_that_there_is_not(side):
    async def scenario():
        async with serving():
            await ready(side)
            for args in ({"categories": ["no_such_check"]}, {"categories": [*ALL, "no_such_check"]}, {"detail": "short"}, {"legacy_sample_limit": -1},
                         {"legacy_sample_limit": audit.MAX_LEGACY_SAMPLE_LIMIT + 1}):
                with pytest.raises(ValueError):
                    side.python(args)
                await side.left_unasked(args, "args_unported")
            # These five are ported nowhere, and a call for all does not ask for them.
            for name in (name for name in audit.OPTIONAL_CATEGORIES if name.startswith("semantic_")):
                assert (await side.told_by({"categories": [ALL[0], name]}))[0] == "args_unported"

    asyncio.run(scenario())
    assert side.told == {"args_unported": 10}


@WIDE
def test_a_time_limit_and_a_bound_of_the_reply_leave_the_whole_call(side):
    async def scenario():
        async with serving():
            await side.write(sound(side))
            await ready(side)
            await served(side, {})
            await side.left_unasked({}, "deadline", budget_ms=lambda _budget: 1)

            def short(state: dict) -> dict:
                return {**state, "audit": {**state["audit"], "common": {**state["audit"]["common"], "most_bytes": 5000}}}
            await side.left_unasked({}, "page_unported", state=short)
            # Python's own reply with no time left says what it left out. The engine gives no part of an audit.
            side.seconds = 0.0
            cut = json.loads(await asyncio.to_thread(side.python, {}))
            assert cut["meta"]["coverage"]["complete"] is False and cut["meta"]["coverage"]["completed_categories"] == [] and cut["budget"]["applied"] is True
            assert cut["findings"] == [] and cut["presentation"]["upstream_findings_complete"] is False
            await side.left_unasked({}, "deadline", budget_ms=lambda _budget: 1)

    asyncio.run(scenario())
    assert side.told == {"served": 1, "deadline": 2, "page_unported": 1}


@WIDE
@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_whole_call_leaves_it_to_python(side, engine, rule):  # noqa: F811
    """As in `test_audit_dates_parity`: the engine is stopped where it lists the receipts of the corrections."""
    async def scenario():
        async with serving():
            await side.write(sound(side))
            corrected = source_corrections.receipt_root(side.root)
            corrected.mkdir(parents=True, exist_ok=True)
            for at in range(20_000):
                (corrected / f"note {at}.txt").touch()
            await ready(side)
            rules = access.access_config_path(side.root) if rule == "access" else policy.governance_root(side.root) / "rules" / "shelf.yaml"
            assert (await side.told_by({"categories": ["stale_review", "tag_inconsistency"]}))[0] is None
            for _ in range(20):
                (corrected / "note 0.txt").rename(corrected / "note.txt")
                (corrected / "note.txt").rename(corrected / "note 0.txt")
                frame = await asyncio.to_thread(side.frame)
                with held_at(corrected, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", {}, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("readonly:\n  - Shelf/\n")
                answer = await asking
                if during:
                    break
            assert during and (answer.status, answer.reason) == ("not_served", "governance"), answer

    asyncio.run(scenario())
    assert side.told == {"served": 1}


# --- Which pages a call reads -----------------------------------------------------------------


@WIDE
def test_a_header_with_a_fault_is_read_as_each_check_of_python_reads_it(side):
    """A key that stands twice and one broken line. The checks of the days, the sweep, and those that read a header a
    second time and strictly leave the call to Python where they meet such a page."""
    strict = {*read_engine_audit_dates_state.CATEGORIES, *read_engine_audit_contradictions_state.CATEGORIES, "name_drift", "stale_review", "custody_source",
              "unprocessed_source"} - OF_POLICY
    faulty = {
        "Shelf/Twice.md": "---\ntype: insight\ntitle: Twice\nstatus: active\ntags: [Elm]\ntags: [elm]\n---\n\nSee [[No such plant]].\n",
        "Shelf/Colon.md": "---\ntype: insight\nnote: Saw: a guide\n---\n\nSee [[Shelf/Twice]].\n",
        "Sources/Notes/Slip.md": "---\ntype: source\ntitle: Slip\ntitle: Slip too\ncaptured: 2026-01-02\n---\n\nA slip.\n",
    }

    async def scenario():
        async with serving():
            await side.write(faulty)
            await ready(side)
            told = {name: (await side.told_by({"categories": [name]}))[0] for name in ALL}
            assert set(told.values()) == {None, "page_unported"}
            assert {name for name, refusal in told.items() if refusal} == strict & set(ALL)
            # The review of the bridges reads no page, but it goes with the checks of the days.
            lenient = [name for name in ALL if name not in strict | OF_POLICY]
            assert {"frontmatter_compliance", "forward_reference"} <= {finding["category"] for finding in (await served(side, {"categories": lenient}))["findings"]}
            assert (await side.told_by({}))[0] == "page_unported"

    asyncio.run(scenario())
    assert side.told["served"] > 30 and set(side.told) == {"served", "page_unported"}


@WIDE
def test_the_names_of_a_call_choose_the_pages_that_it_reads(side):
    """A page that only Python judges is in the way of the calls that read it, and of no other one."""
    gone = side.path("Sources/Notes/gone.pdf")
    without = ("owner_identity", "skill_findings", "project_binding", "relationship_orphan", audit.RELATION_GENERIC_SHARE_CATEGORY, "pack_part_held")

    async def scenario():
        async with serving():
            await side.write({"Sources/Notes/Card.md": slip("Card", evidence_file=gone), "Sources/Notes/Aside.md": slip("Aside", captured="2026-03-04", custody_only=True),
                              "Shelf/Oak.md": page("Oak", "See [[No such plant]].")} | {f"Claims/{name}.md": near(name, vector) for name, vector in (("Plane", "v0x4096"), ("Chisel", "v0x3300"))})
            await ready(side)
            alone = {name: await served(side, {"categories": [name], "detail": "full"}) for name in ("custody_source", "source_pointer_drift", "corpus_contradictions")}
            assert all(reply["findings"] for reply in alone.values()), alone
            for name, reply in alone.items():
                # The same findings from the pages of all.
                both = await served(side, {"categories": [name, "forward_reference"], "detail": "full"})
                assert [finding for finding in both["findings"] if finding["category"] == name] == reply["findings"]
            await served(side, {"categories": ["source_pointer_drift"]})
            assert side.path("Shelf/Oak.md") not in side.recorded

            await side.write({"Shelf/Scoped.md": page("Scoped", "x", registry_scope="quay")})
            await ready(side)
            for names in (["source_pointer_drift"], list(without), *([name] for name in without)):
                await served(side, {"categories": names})
            for names in (["custody_source"], ["source_pointer_drift", "custody_source"], ["source_pointer_drift", "owner_identity"], [*without, "tag_inconsistency"], []):
                assert (await side.told_by({"categories": names}))[0] == "page_unported", names

    asyncio.run(scenario())
    assert side.told == {"served": 15, "page_unported": 5}


@WIDE
def test_pages_of_every_shape_beside_and_in_the_store(side):
    composed, decomposed = unicodedata.normalize("NFC", "Shelf/Caf\u00e9.md"), unicodedata.normalize("NFD", "Shelf/Caf\u00e9")
    text = page("Oak", "See [[No such plant]], [[Shelf/ZINC]], [[shelf/zinc]], [[Cafe\u0301]] and [[Caf\u00e9]].", tags=["Hand Saw"])

    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "Ore.", tags=["hand-saw"]), composed: text, f"{decomposed}s/Fir.md": text, "Shelf/Twice.md.md": text, "Shelf/Empty.md": "",
                              "Shelf/Only header.md": "---\ntype: insight\n---", "Shelf/Windows.md": text.replace("\n", "\r\n")})
            await ready(side)
            # This one gets no vectors.
            await side.write({"Shelf/Bytes.md": b"\xff" + text.encode()})
            await settled(side)
            whole = json.dumps(await served(side, {}))
            assert {"forward_reference", "tag_inconsistency"} <= names_of(whole)

            # What only the disk has: Python walks it, and says of some of it what only its own readers know.
            shelf = side.root / side.path("Shelf")
            (shelf / ".dot.md").write_text(text)
            (shelf / ".bytes.md").write_bytes(b"\xff")
            told = {name: (await side.told_by({"categories": [name]}))[0] for name in ALL}
            assert {name: refusal for name, refusal in told.items() if refusal} == {
                "embedding_drift": "page_unported", "graph_drift": "page_unported", "relation_debt": "page_unported", "name_drift": "page_unported",
                "path_variants": "page_unported", "note_cohesion": "derivation_behind"}
            assert side.path("Shelf/.dot.md") in {finding["path"] for finding in (await served(side, {"categories": [name for name, refusal in told.items() if not refusal]}))["findings"]}
            assert side.path("Shelf/.dot.md") in side.recorded
            (shelf / ".bytes.md").unlink()

            # A link and a file with a second name are opened by neither side as a page.
            (shelf / ".dot.md").unlink()
            (shelf / ".dot.md").symlink_to(shelf / "Zinc.md")
            assert (await side.told_by({}))[0] == "vault_layout"
            await served(side, {"categories": ["tag_inconsistency", "index_drift"]})
            (shelf / ".dot.md").unlink()
            os.link(shelf / "Zinc.md", shelf / ".dot.md")
            assert (await side.told_by({}))[0] == "vault_layout"
            await served(side, {"categories": ["tag_inconsistency", "index_drift"]})
            (shelf / ".dot.md").unlink()
            # One that the engine may not read. The owner of the machine may read each file.
            (shelf / ".dot.md").write_text(text)
            (shelf / ".dot.md").chmod(0)
            if not os.access(shelf / ".dot.md", os.R_OK):
                assert (await side.told_by({"categories": ["broken_wikilink", "tag_inconsistency"]}))[0] == "page_unported"
            (shelf / ".dot.md").unlink()

            # The reviews take the stem of a page by the small ending alone, and so hand the whole call back.
            await side.write({"Shelf/LOUD.MD": text})
            await settled(side)
            for names in (["custody_source"], ["unprocessed_source"], ["stale_review"], []):
                assert (await side.told_by({"categories": names}))[0] == "name_unresolved"
            assert side.path("Shelf/LOUD.MD") in {finding["path"] for finding in (await served(side, {"categories": ["forward_reference"]}))["findings"]}

    asyncio.run(scenario())
    assert side.told["served"] > 40


@WIDE
def test_a_page_that_waits_for_its_index_leaves_the_checks_that_need_it(side, monkeypatch):
    async def scenario():
        async with serving():
            await side.write(sound(side))
            await ready(side)
            monkeypatch.setattr(derivation, "drain", lambda *_args, **_kwargs: derivation.Drained(cut=True))
            late = side.path("Shelf/Late.md")
            writes = [vault.PlannedWrite(path=side.root / late, content=page("Late", "See [[No such plant]].", tags=["Wood"]))]
            await asyncio.to_thread(store_media.on_store_thread, side.root, lambda: vault.batch_atomic_write(writes, vault_root=side.root))
            # Some checks read the projection. Only the derived rows should be behind.
            await landed(side.root, late)
            assert (side.root / late).is_file()
            assert underived(side.root, late)
            told = {name: (await side.told_by({"categories": [name]}))[0] for name in ALL}
            assert set(told.values()) == {None, "derivation_behind"}, told
            assert (await side.told_by({}))[0] == "derivation_behind"
            behind = {name for name, refusal in told.items() if refusal}
            assert {"stale_review", "custody_source", "unprocessed_source", "corpus_contradictions"} <= behind and behind.isdisjoint({"tag_inconsistency", "frontmatter_compliance"})
            # The checks of the pages alone read the late page from the store.
            found = await served(side, {"categories": ["tag_inconsistency", "forward_reference"]})
            assert found["summary"].keys() == {"tag_inconsistency", "forward_reference"} and late in side.recorded
            assert underived(side.root, late), "the case reads a page that its derivation has not reached"

    asyncio.run(scenario())
    assert side.told["served"] > 30 and set(side.told) == {"served", "derivation_behind"}


# --- Twins of `tests/test_audit_overhaul.py` and `tests/test_audit_budget.py` ------------------


@WIDE
def test_the_cases_of_the_overhaul(side):
    kept = "type: insight\nstatus: active\ncreated: 2026-05-15\nupdated: 2026-05-15\ntags: []"
    registry = ("projects:\n  alder: {folder: Alder, category: product}\n  birch: {folder: Birch, category: product, tenant_scoped: true}\n"
                "  q: {folder: Q, category: product}\n")

    async def scenario():
        async with serving():
            await side.write({
                "Shelf/Code.md": f"---\n{kept}\n---\n\n# Code\n\n```bash\ngrep '[[:space:]]' file.txt\n[[Should/Not/Be/Flagged]]\n```\n\nUse `[[:digit:]]` for digits.\n",
                "Sources/Articles/2026-05-15-tool-manual.md": '---\ntype: source\nsource_type: article\ncaptured: 2026-05-15\ntitle: "Tool Manual"\ntags: []\ningested_into: []\n---\n\n# Source: Tool Manual\n',
                "Shelf/By title.md": f"---\n{kept}\n---\n\n# By title\n\nSee [[Tool Manual]] and [[{side.path('Shelf/Code')}#mechanism]].\n",
                "Shelf/Broken.md": f"---\n{kept}\n---\n\n# Broken\n\nSee [[Gone.pdf]].\n",
                "Notes/Patterns/incomplete.md": "---\ntype: pattern\nstatus: active\nupdated: 2026-05-15\ntags: []\n---\n\n# Incomplete\n",
                "Notes/Patterns/singular.md": "---\ntype: pattern\nproject: alder\nstatus: active\ncreated: 2026-05-15\nupdated: 2026-05-15\ntags: []\n---\n\n# Singular\n",
                registry_file(side, "project-keys.yaml"): registry,
                **{f"Notes/Research/Tenants/{name}.md": f"---\ntype: research-note\nproject: {name}\ntenant: acme\nstatus: active\ncreated: 2026-05-15\nupdated: 2026-05-15\ntags: []\n---\n\n# {name}\n"
                   for name in ("alder", "birch", "q")},
                **{f"Shelf/{name}.md": f"---\n{kept}\nprojects: {listed}\ntenant: acme\n---\n\n# {name}\n" for name, listed in (("accepted", "[alder, birch]"), ("flagged", "[alder]"))},
            })
            await ready(side)
            for args in ({"categories": ["broken_wikilink", "frontmatter_compliance"]}, {}):
                found = (await served(side, args))["findings"]
                links = [finding["detail"] for finding in found if finding["category"] == "broken_wikilink"]
                assert len(links) == 1 and "Gone.pdf" in links[0]
                stems = lambda word: {Path(finding["path"]).stem for finding in found if finding["category"] == "frontmatter_compliance" and word in finding["detail"]}  # noqa: E731, B023
                assert stems("`tenant:") == {"alder", "q", "flagged"} and "singular" in stems("projects") and "incomplete" in stems("created")
            with pytest.raises(ValueError, match="unknown audit categories.*'nope'"):
                side.python({"categories": ["nope"]})
            await side.left_unasked({"categories": ["nope"]}, "args_unported")

    asyncio.run(scenario())
    assert side.told == {"served": 2, "args_unported": 1}


@WIDE
@pytest.mark.parametrize("detail", ["actionable", "full"])
def test_a_check_that_is_not_complete_leaves_the_others_complete(side, detail):
    """The twin of the cases of a capped and of an unavailable check: the report says that it is not whole."""
    held = "pack_part_held"

    async def scenario():
        async with serving():
            await side.write({"Shelf/Oak.md": page("Oak", "Oak.", tags=["Hand Saw", "hand_saw"])})
            await ready(side)
            part = {"id": "zinc", "disposition": "created", "kind": "skill", "target": side.path("Skills/plane/SKILL.md"), "held": {"reason": "edited_by_you", "proposed": {}}}
            for number in range(record.PAGE_SIZE + 1):
                pack(side, f"pack-{number}", [dict(part)])
            for seconds in (None, 60.0):
                side.seconds = seconds
                for args in ({"categories": [held, "tag_inconsistency"]}, {}):
                    reply = await served(side, {**args, "detail": detail})
                    assert reply["meta"]["coverage"][held] == "partial" and {"tag_inconsistency", held} <= reply["summary"].keys()
                    assert reply["presentation"]["upstream_findings_complete"] is (seconds is None)
                    if seconds is not None:
                        coverage = reply["meta"]["coverage"]
                        assert coverage["complete"] is False and held not in coverage["completed_categories"] and "tag_inconsistency" in coverage["completed_categories"]
                        assert reply["presentation"]["observation_complete"] is reply["presentation"]["legacy_backlog_complete"] is False

    asyncio.run(scenario())
    assert side.told == {"served": 4}


# --- The drawn calls --------------------------------------------------------------------------


def drawn(seed: int, count: int | None = None) -> list[dict]:
    """Neither the vault nor the store is there: the calls rest on the seed alone."""
    return list(itertools.islice(drawn_audit_whole.draw(random.Random(seed), Path("/nowhere"), Path("/nowhere/none.sqlite")), count))


def test_a_seed_draws_the_same_calls_again_in_every_form_and_ends():
    asked = drawn(7)
    assert asked == drawn(7) != drawn(8)
    named = [args["categories"] for args in asked if args.get("categories")]
    forms = {json.dumps({**args, **({"categories": sorted(args["categories"])} if "categories" in args else {})}, sort_keys=True) for args in asked}
    assert len(forms) == len(asked) >= 1000
    assert {name for names in named for name in names} == set(ALL)
    assert all(sum(not group.isdisjoint(names) for group in map(set, GROUPS)) > 1 for names in named)
    assert {args.get("detail") for args in asked} == {None, "actionable", "full"}
    assert {args.get("legacy_sample_limit") for args in asked} == {None, *range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1)}
    for whole in ({}, {"categories": []}):
        assert whole in asked
    assert any(len(names) == len(ALL) for names in named)


@WIDE
def test_the_engine_answers_the_drawn_calls_in_the_frame_of_the_table(side, monkeypatch, tmp_path):
    kind = KINDS["audit_whole"]
    assert (kind.draw, kind.operation, kind.function) == (drawn_audit_whole.draw, "audit", "op_audit")

    async def scenario():
        async with serving():
            await filled(side, tmp_path, monkeypatch, with_collections=False)
            side.tabled = True
            asked = drawn(11, 40)
            assert any(not args.get("categories") for args in asked) and any(args.get("categories") for args in asked)
            assert await asyncio.to_thread(side.python, asked[0]) == await asyncio.to_thread(side.python, asked[0])
            for args in asked:
                await served(side, args)

    asyncio.run(scenario())
    assert side.told == {"served": 40}
