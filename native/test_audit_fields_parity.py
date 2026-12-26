"""Compare the engine's audit of fields, tags and vocabulary with Python's.

Python is the oracle: ``commands.op_audit`` on the same vault. A reply must be the same text, with the keys in Python's
order at every depth, both for a call with a budget, which the service always makes, and for one without. Every case
that the engine leaves to Python names the reason, and each test counts what the engine served, so a test that compares
nothing fails.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import hashlib
import io
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native", REPOSITORY / "tests"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import conftest  # noqa: E402
import test_review_parity as review  # noqa: E402
from test_connect_parity import fail_derivation  # noqa: E402
from test_read_page_parity import (  # noqa: E402
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    owner_frame,
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_search_parity import serving  # noqa: E402

from benchmarks.read_conformance import drawn_audit_fields  # noqa: E402
from evermatter import (  # noqa: E402
    access,
    audit,
    commands,
    context_catalogue,
    entity_types,
    init,
    read_engine_audit_fields_state,
    read_engine_audit_state,
    read_engine_client,
    read_engine_search_state,
    relation_census,
    request_budget,
    source_corrections,
    vault,
    working_set_index,
)
from evermatter.collection_store import ownership  # noqa: E402
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import media as store_media  # noqa: E402
from evermatter.vault_store import name_advice, projector  # noqa: E402

pytestmark = pytest.mark.timeout(400)

# As in `test_review_parity`: the module holds the shared fixtures, so they isolate its tests with and without `-p conftest`.
for _name, _held in vars(conftest).items():
    if isinstance(_held, type(conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

LAYOUTS = review.LAYOUTS
OLD_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
page = review.page


def budgeted(call, *args):
    """What `call` gives under the budget of a call of the service."""
    token = request_budget.set_current(request_budget.RequestBudget(seconds=300))
    try:
        return call(*args)
    finally:
        request_budget.reset_current(token)


class Side(review.Side):
    """One vault with the engine open on it, and the two answers to an audit."""

    records: dict[str, int]
    #: The categories for whose checks the frame carries the worker's part.
    asked = read_engine_audit_fields_state.CATEGORIES

    async def bytes_written(self, rel: str, body: bytes) -> None:
        """Save a page that is no text. The writer takes such bytes only for a new file."""
        def commit() -> None:
            content = vault.PreparedBinaryContent(io.BytesIO(body), len(body), hashlib.sha256(body).hexdigest())
            write = vault.PlannedWrite(self.root / self.path(rel), content, create_only=True, expected_hash=vault.MISSING_CONTENT_HASH)
            vault.batch_atomic_write([write], vault_root=self.root)
        await asyncio.to_thread(store_media.on_store_thread, self.root, commit)

    def python(self, args: dict) -> str:
        return json.dumps(commands.op_audit(self.root, **args), ensure_ascii=False)

    def frame(self) -> dict:
        frame = owner_frame(self.root)
        frame["state"]["audit"] = read_engine_audit_state.audit_frame_state(self.root, self.asked)
        frame["state"]["search"] = read_engine_search_state.search_frame_state(self.root)
        catalogue = context_catalogue.sidecar_path(self.root)
        if catalogue.exists():
            frame["store"]["files"][catalogue.name] = read_engine_client.file_identity(catalogue)
        return frame

    def ask(self, args: dict, **frame) -> read_engine_client.EngineReply:
        request = self.frame()
        for name, change in frame.items():
            request[name] = change(request[name])
        return self.engine.request("audit", args, **request)

    async def same(self, args: dict, refusals: tuple[str, ...] = ()) -> dict | None:
        """Python's reply without a budget, which the engine gives too, as it gives the one with a budget."""
        for attempt in range(4):
            pairs = []
            for around in (lambda call, *given: call(*given), budgeted):
                oracle = await asyncio.to_thread(around, self.python, args)
                pairs.append((oracle, await asyncio.to_thread(around, self.ask, args)))
            if all(served.status == "served" and json.dumps(served.reply, ensure_ascii=False) == oracle for oracle, served in pairs):
                assert pairs[0][0] != pairs[1][0], "a budget adds what the call completed"
                self.told["served"] += 1
                self.records = {record["path"]: record["revision"] for record in pairs[0][1].records}
                reply = json.loads(pairs[0][0])
                for finding in reply["findings"]:
                    pages = {path for path in (finding["path"], *finding.get("paths", ())) if path.endswith(".md")}
                    assert pages <= set(self.records), "each page that the reply names has a record"
                assert not any(review.passed({"mode": "audit", **args}, served) for _, served in pairs), (args, pairs[0][0][:2000])
                return reply
            if pairs[0][1].status != "served" and pairs[0][1].reason in refusals:
                self.told[pairs[0][1].reason] += 1
                return None
            # Work of the service between the two calls can change the vault.
            await asyncio.sleep(0.3 * (attempt + 1))
        for oracle, served in pairs:
            assert served.status == "served", (args, served.reason, oracle[:2000])
            assert json.dumps(served.reply, ensure_ascii=False, indent=1) == json.dumps(json.loads(oracle), ensure_ascii=False, indent=1), args
        raise AssertionError(args)

    async def both(self, *categories: str) -> list[dict]:
        """The findings of these categories, compared in both details."""
        await self.same({"categories": list(categories)})
        return (await self.same({"categories": list(categories), "detail": "full"}))["findings"]


@pytest.fixture(params=list(LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, LAYOUTS[request.param])


def headed(header: str, body: str = "# A tool\n") -> str:
    """A page whose header is this text."""
    return f"---\n{header}\n---\n\n{body}"


# --- Tags ------------------------------------------------------------------------------------

TAGS = "tag_inconsistency"


def test_the_spellings_of_a_tag_are_compared_as_python_compares_them(side):
    async def scenario():
        async with serving():
            assert await side.both(TAGS) == []
            await side.write({"Shelf/Zinc.md": page("Zinc", "", tags=["hand-saw", "oak"]), "Shelf/Brass.md": page("Brass", "", tags="workflow"),
                              "Shelf/Copper.md": page("Copper", "", tags=["workflows", "oak"])})
            assert await side.both(TAGS) == [], "a plural is no spelling of its singular"
            await side.write({
                # A tie by count goes to the last by letter, and the order is that of the first sight.
                "Shelf/Anvil.md": page("Anvil", "", tags=["Zig Zag", "zig_zag", "Hand Saw", "hand_saw"]),
                "Shelf/Bellows.md": page("Bellows", "", tags=["hand_saw", "HAND  SAW", "hand-saw", "hand-saw"]),
                "Shelf/One text.md": page("One text", "", tags="oak, elm"), "Shelf/Other text.md": page("Other text", "", tags="Oak,_elm"),
                "Shelf/Odd.md": headed("tags: [2026, 1.5, yes, ~, [nested, Nested], Oak, 'it''s', \"IT'S\", 'say \"it''s\"', 'Say \"it''s\"', 'back\\slash', 'Back\\slash']"),
                "Shelf/Letters.md": page("Letters", "", tags=["Õunapuu", "õunapuu", "zero\u200bwidth", "Zero\u200bwidth", "a\u00a0b", "a b", "", " ", "_", "Straße", "STRASSE"]),
                "Shelf/Mapped.md": headed("tags: {a: b}"), "Shelf/None.md": headed("tags:"), "Bare.md": "no header\n",
            })
            found = await side.both(TAGS)
            assert len(found) > 8, found
            assert any("\\u200b" in finding["detail"] for finding in found) and any("\\xa0" in finding["detail"] for finding in found)
            assert any('"it\'s"' in finding["detail"] for finding in found) and any("'back\\\\slash'" in finding["detail"] for finding in found)
            # The page that is only counted for the kept spelling has a record too.
            assert side.path("Shelf/Zinc.md") in side.records
            await side.write({"Shelf/New letter.md": page("New letter", "", tags=["\u1c89"])})
            await side.refused({"categories": [TAGS]}, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == 6


def test_a_replaced_source_uses_no_tag_and_has_no_finding(side):
    source = page("Old lathe", "The old text.", type="source", exomem_id=OLD_ID, tags=["Lathe", "turning"], project="no-such-project")

    async def scenario():
        async with serving():
            await side.write({"Sources/Notes/Old lathe.md": source, "Shelf/New lathe.md": page("New lathe", f"For {OLD_ID}.", tags=["lathe", "Turning"]),
                              "Shelf/Third.md": page("Third", "", tags=["Turning", "turning"])})
            assert len(await side.both(TAGS)) == 2 and len(await side.both(PROJECT)) == 1
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            found = await side.both(TAGS)
            assert len(found) == 1 and "Old lathe" not in found[0]["detail"], found
            assert await side.both(PROJECT) == []
            assert await side.same({"categories": [PROJECT, TAGS]})

    asyncio.run(scenario())
    assert side.told["served"] == 9


# --- Projects --------------------------------------------------------------------------------

PROJECT = "unregistered_project_key"


def registry_file(side: Side, name: str) -> str:
    return f"_Schema/{name}"


def test_a_page_with_a_project_that_the_registry_lacks_is_found_as_python_finds_it(side):
    async def scenario():
        async with serving():
            assert await side.both(PROJECT) == []
            await side.write({"Shelf/Kept.md": page("Kept", "", project="work", projects=["personal", " work "])})
            assert await side.both(PROJECT) == []
            await side.write({
                "Shelf/Zinc.md": page("Zinc", "", project="quay", projects=["quay", "Work", "alder"]),
                "Shelf/Nested.md": headed("project: [[travel]]\nprojects: [[a, [b]], {c: d}, yes, 0, 7, 2.50, 2026-02-03, '', ' ', 'it''s', 'õu\u200be']"),
                "Shelf/Words.md": page("Words", "", projects="one, two"), "Shelf/None.md": headed("project:\nprojects: no"),
            })
            found = await side.both(PROJECT)
            assert {"`project: 'quay'`", "`projects: 'alder'`", "`projects: '2.5'`", '`projects: "it\'s"`'} <= {finding["detail"].split(" not in ")[0] for finding in found}
            registry = side.path(registry_file(side, "project-keys.yaml"))
            assert side.records[registry] > 0, "the registry decides each finding"
            # The vault's own registry adds a project.
            text = (side.root / registry).read_text(encoding="utf-8")
            await side.write({registry_file(side, "project-keys.yaml"): text.replace("projects:\n", "projects:\n  quay: {folder: Quay, category: work}\n", 1)})
            assert "`project: 'quay'`" not in json.dumps(await side.both(PROJECT))
            # A state of another moment than the store's.
            before = read_engine_audit_fields_state.fields_state(side.root)
            await side.write({registry_file(side, "project-keys.yaml"): text})
            await side.refused({"categories": [PROJECT]}, "registry_skew", state=lambda state: {**state, "audit": {**state["audit"], "fields": before}})
            await side.write({"Shelf/Time.md": headed("project: 2026-02-03 04:05:06")})
            await side.refused({"categories": [PROJECT]}, "page_unported")
            assert await side.both(TAGS) == []

    asyncio.run(scenario())
    assert side.told["served"] == 10


# --- Headers ---------------------------------------------------------------------------------

HEADERS = "frontmatter_compliance"


def test_what_a_header_breaks_is_told_as_python_tells_it(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Kept.md": headed("type: insight\nstatus: active\nupdated: 2026-01-02"), "Bare.md": "No header.\n"})
            await side.both(HEADERS)
            await side.write({
                "Shelf/Twice.md": headed("tags: [a]\ntype: insight\nb: 1\ntags: [b]\nb: 2"),
                "Shelf/Twice held.md": headed(f"exomem_id: {OLD_ID}\na: 1\na: 2"), "Shelf/Twice empty id.md": headed("exomem_id:\na: 1\na: 2"),
                "Shelf/Colon.md": headed("title: A saw: how to set it\ntype: insight"), "Shelf/Colon end.md": headed("type: insight\ntitle: Note:"),
                "Shelf/No colon.md": headed("type: insight\nsome words\ntags: [a]"), "Shelf/Windows.md": "---\r\na: 1\r\na: 2\r\n---\r\nb",
                "Shelf/Gap.md": headed("tags:\n\n  - oak\n\nConfidence: 0.5\ntype: Insight "), "Shelf/Open.md": "---\na: 1\na: 2\n", "Shelf/Empty.md": "",
                "Shelf/Only.md": "---\ntype: insight\n---", "Shelf/Nothing.md": "---\n---\n", "Shelf/Note.md": "---\n# nothing here\n---\nb",
                "Shelf/Excluded.md": headed("DECAY_AT: x\nconfidence: 1"), "Shelf/Type list.md": headed("type: [insight]\nexpires_at: 1"),
                "Shelf/Unknown.md": page("Unknown", "", type="gad'get \u200b", status="whirling"), "Shelf/Blank type.md": headed("type: '  '\nstatus: whirling"),
                "Shelf/State.md": page("State", "", type="insight", status="whir\"l'ing"), "Shelf/State kept.md": page("State kept", "", type="insight", status=" ACTIVE "),
                "Shelf/State number.md": headed("type: insight\nstatus: 3"), "Shelf/Quote's \u00f5un.md": headed("type: insight"),
                "Shelf/Pattern.md": headed("type: pattern\nproject: work\nupdated: 0"), "Shelf/Pattern both.md": headed("type: pattern\nproject: work\nprojects: [work]"),
                "Shelf/Tenant.md": headed("type: insight\ntenant: north\nprojects: [work, 'quay']"), "Shelf/Tenants.md": headed("type: insight\ntenant: [north, 2, 1.5, yes, ~, {a: b}]"),
                "Shelf/No tenant.md": headed("type: insight\ntenant: ''"),
                "Shelf/Shelf.md": headed("type: collection\nitem_schema:\n  fields:\n    name: text\n    Confidence: number"),
                "Shelf/Log.md": headed("type: collection\nstorage:\n  strategy: markdown-log\n  item_heading:\n    note:\n      field: decay_at"),
                "Shelf/Log kept.md": headed("type: collection\nstorage:\n  strategy: rows\n  item_heading:\n    note:\n      field: decay_at"),
            })
            found = await side.both(HEADERS)
            told = lambda name: [finding["detail"] for finding in found if finding["path"].endswith(f"/{name}.md")]  # noqa: E731
            assert ["duplicate key at line 5" in told("Twice")[0], "holds an identity" in told("Twice held")[0], "holds an identity" in told("Twice empty id")[0]] == [True] * 3
            assert "at line 2" in told("Colon")[0] and "at line 3" in told("Colon end")[0] and "at line 4" in told("No colon")[0]
            assert told("Open") == told("Nothing") == told("Blank type") == told("Log kept")[1:] == [] and len(told("Gap")) >= 1
            assert "item_schema.fields declares" in told("Shelf")[0] and "note field declares" in told("Log")[0]
            assert any("singular" in detail for detail in told("Pattern")) and not any("singular" in detail for detail in told("Pattern both"))
            assert any(detail.startswith("`tenant: 'north'`") for detail in told("Tenant")) and not any("tenant" in detail for detail in told("No tenant"))
            assert any("Unregistered page status" in detail for detail in told("State")) and not any("status" in detail and "Unreg" in detail for detail in told("State kept"))
            # The vault's own registries: a type, a status and a project with tenants.
            await side.write({
                registry_file(side, "note-types.yaml"): "schema_version: 1\nentries:\n  gadget:\n    label: Gadget\n    parent: insight\n    attributes: {folder: Gadgets}\n",
                registry_file(side, "statuses.yaml"): "schema_version: 1\nentries:\n  whirling:\n    label: Whir l ing\n    aliases: [Spinning top]\n    status: active\n    attributes: {class: live}\n",
            })
            assert read_engine_audit_fields_state.fields_state(side.root)["compliance"] is not None, "the invented entries must be valid"
            await side.write({"Shelf/Gadget.md": headed("type: GADGET\nstatus: spinning_TOP"), "Shelf/Other gadget.md": headed("type: gadget\nstatus: spun")})
            found = await side.both(HEADERS)
            assert not any("Unregistered" in detail for detail in told("Gadget")) and any("Unregistered page status 'spun'" in detail for detail in told("Other gadget"))
            assert side.records[side.path(registry_file(side, "note-types.yaml"))] > 0 and side.records[side.path(registry_file(side, "statuses.yaml"))] > 0
            registry = registry_file(side, "project-keys.yaml")
            text = (side.root / side.path(registry)).read_text(encoding="utf-8")
            await side.write({registry: text.replace("projects:\n", "projects:\n  quay: {folder: Quay, category: work, tenant_scoped: true}\n", 1)})
            found = await side.both(HEADERS)
            assert not any("tenant" in detail for detail in told("Tenant")) and any("tenant" in detail for detail in told("Tenants"))
            await side.write({registry_file(side, "statuses.yaml"): "schema_version: 7\n"})
            await side.refused({"categories": [HEADERS]}, "registry_skew")
            await side.both(PROJECT)

    asyncio.run(scenario())
    assert side.told["served"] == 10


@pytest.mark.parametrize("header", ["tags: &a [oak]\nmore: *a", "a: 1\n\tb: 2", "- oak\n- elm", "words", "title: 'open", "type: insight\ntenant: 2026-02-03", "a: {b: 1, b: 2}"])
def test_a_header_that_only_python_reads_goes_back(tmp_path, monkeypatch, coordinator_url, engine, header):  # noqa: F811
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)

    async def scenario(side):
        async with serving():
            await side.write({"Shelf/Odd.md": headed(header)})
            await side.refused({"categories": [HEADERS]}, "page_unported")

    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        managed = "Knowledge Base/" if (root / "Knowledge Base").is_dir() else ""
        asyncio.run(scenario(Side(root, engine_client, managed)))


def test_a_header_with_a_fault_goes_back_beside_a_check_of_another_group(side):
    """Some of those checks read a header by Python's strict reader, which refuses this one."""
    side.asked = {*read_engine_audit_fields_state.CATEGORIES, "question_aging"}

    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": headed("type: insight\ntags: [Oak, oak]")})
            await side.same({"categories": [TAGS, "question_aging"]})
            for rel, header in (("Shelf/Twice.md", "tags: [Elm]\ntags: [elm]"), ("Shelf/Colon.md", "title: Saw: a guide")):
                await side.write({rel: headed(header)})
                await side.same({"categories": [TAGS, HEADERS]})
                await side.refused({"categories": [TAGS, "question_aging"]}, "page_unported")
                await side.write({rel: headed("type: insight")})

    asyncio.run(scenario())
    assert side.told == {"served": 3, "page_unported": 2}


# --- Entities --------------------------------------------------------------------------------

KINDS = "entity_type_unregistered"
ROLES = "relationship_role_unmapped"


def test_an_entity_type_that_the_registry_lacks_is_proposed_as_python_proposes_it(side):
    def thing(kind, body: str = "Text.", **front) -> str:
        return page("Thing", body, type="entity", entity_type=kind, **front)

    async def scenario():
        async with serving():
            await side.write({"Entities/Tools/Plane.md": thing("library"), "Entities/Loose.md": thing("whirligig"), "Shelf/Beside.md": thing("whirligig"),
                              "Entities/Bells/One.md": thing("library"), "Entities/Bells/Two.md": page("Two", "", type="entity")})
            await side.both(KINDS)
            await side.write({
                # One type in two folders: the one with more pages is proposed, and each folder has its own carrier.
                "Entities/Whirls/Z.md": thing("Whirl i gig", tags=["a", "yes"]), "Entities/Whirls/A.md": thing("whirl-i-gig"), "Entities/Gigs/B.md": thing("Whirl I Gig!"),
                "Entities/Gigs/C.md": thing("tidal-clock"), "Entities/Kilns/D.md": thing("tidal-clock"),
                # A shipped folder makes the shipped type the parent, and the name of the new folder is derived.
                "Entities/Libraries/E.md": thing("harbour bus"), "Entities/Libraries2/F.md": thing("harbour bus stop"),
                "Entities/Con/G.md": thing("3d-printer"), "Entities/Aux.x/G.md": thing("bus"), "Entities/a|b/H.md": thing("glass"),
                "Entities/\u00d5unad/I.md": thing("\u00f5un"), "Entities/\uff21pples/J.md": thing("apple tree"), "Entities/Tidal/K.md": thing("\u6a39"),
                "Entities/Quote's/L.md": thing("say 'so' \"now\""), "Entities/Tools/M.md": thing(["library"]), "Entities/Tools/N.md": thing("Libraries"),
                "Entities/Long/O.md": thing("long thing", body="\n\nB\n", note="word " * 40 + "end", made="2026-01-02", **{"\u00f5un": [1.5, None, {"b": 1, "a": []}]}),
                # A folder that holds three pages of known types, and one that holds an unknown one too.
                "Entities/Bells/Three.md": thing("concept"), "Entities/Sun dials/1.md": thing("library"), "Entities/Sun dials/2.md": thing("library"), "Entities/Sun dials/3.md": thing("library"),
                "Entities/Mixed/1.md": thing("library"), "Entities/Mixed/2.md": thing("library"), "Entities/Mixed/3.md": thing("tidal-clock"),
            })
            found = await side.both(KINDS)
            assert sum("live under unregistered folder" in finding["detail"] for finding in found) == 3
            assert any("proposal_carrier" in finding["meta"] for finding in found) and any("reason" in finding["meta"] for finding in found)
            assert len(json.dumps(found)) > 5000 and side.path("Entities/Whirls/Z.md") in side.records
            # A type that the vault's registry adds, with a facet.
            await side.write({registry_file(side, "entity-types.yaml"): (
                "schema_version: 1\nentity_types:\n  tidal-clock:\n    folder: Kilns\n    label: Tidal clock\n    aliases: [sea clock]\n    capture_guidance: Text \u00f5.\n"
                "  bell:\n    folder: Bells\n    label: Bell\n    aliases: []\n    parent: library\n    capture_guidance: Text.\n    status: deprecated\n"
                "facets:\n  tidal-clock:\n    period: {cardinality: single, value: text}\n")})
            state = read_engine_audit_fields_state.fields_state(side.root)["entities"]
            assert state is not None and "sea-clock" in state["known"], entity_types.load_entity_types(side.root).findings
            await side.write({"Entities/New/1.md": thing("sea bells"), "Entities/New/2.md": thing("Sea Clock"), "Entities/Bells/4.md": thing("sea bells")})
            found = await side.both(KINDS)
            assert not any("tidal" in finding["detail"] for finding in found)
            await side.write({"Entities/Bells/5.md": thing("bell")})
            await side.refused({"categories": [KINDS]}, "page_unported")
            await side.write({"Entities/Bells/5.md": thing("library"), registry_file(side, "entity-types.yaml"): "schema_version: 1\nentity_types: {Bad Id: {}}\n"})
            await side.refused({"categories": [KINDS]}, "registry_skew")
            await side.write({registry_file(side, "entity-types.yaml"): "schema_version: 1\nentity_types: {}\n", "Entities/\u00c4rm/1.md": thing("library"),
                              "Entities/\u00c4rm/2.md": thing("library"), "Entities/\u00c4rm/3.md": thing("library")})
            await side.refused({"categories": [KINDS]}, "name_unresolved")

    asyncio.run(scenario())
    assert side.told["served"] == 6


def test_a_relationship_without_a_role_is_proposed_as_python_proposes_it(side):
    def person(value, **front) -> str:
        return page("A person", "", **{"type": "entity", "entity_type": "person", "relationship": value, **front})

    async def scenario():
        async with serving():
            await side.write({"Entities/People/Kept.md": person("Mother"), "Shelf/Beside.md": person("colleague"), "Entities/People/Note.md": person("colleague", type="insight"),
                              "Entities/People/List.md": person(["colleague"]), "Entities/People/Blank.md": person("  "), "Entities/People/None.md": person(None)})
            assert await side.both(ROLES) == []
            names = ["Colleague", " colleague ", "COLLEAGUE", "Rowing coach", "rowing\u2010coach", "neighbour\u2019s baker", "one two three four", "\u6a39", "\u00f5ue sober",
                     "a/b", "3rd baker", "x" * 65, "say \"so\"", "back\\slash", "\uff22aker", "baker", "mother-in", "tail-", "zero\u200bwidth"]
            await side.write({f"Entities/People/{at:02}.md": person(name) for at, name in enumerate(names)} | {f"Entities/People/More {at}.md": person("Baker") for at in range(7)})
            found = await side.both(ROLES)
            assert found[0]["meta"]["page_count"] == 9 and len(found[0]["meta"]["examples"]) == 5
            assert {"proposal" in finding["meta"] for finding in found} == {True, False}
            # The vault's own registry adds a role, whose form a page has.
            await side.write({registry_file(side, "relationship-roles.yaml"): "schema_version: 1\nentries:\n  baker:\n    label: Baker\n    aliases: [rowing coach]\n"})
            assert read_engine_audit_fields_state.fields_state(side.root)["roles"] is not None
            found = await side.both(ROLES)
            assert "baker" not in {finding["meta"]["review_partition"] for finding in found}
            assert side.records[side.path(registry_file(side, "relationship-roles.yaml"))] > 0

    asyncio.run(scenario())
    assert side.told["served"] == 6


# --- Names -----------------------------------------------------------------------------------

BINDINGS = "project_binding"
VARIANTS = "path_variants"
ADVICE = audit.OUTSIDE_NAME_ADVICE


def test_a_value_that_two_projects_list_is_told_as_python_tells_it(side):
    async def scenario():
        async with serving():
            assert await side.both(BINDINGS) == []
            registry = registry_file(side, "project-keys.yaml")
            text = (side.root / side.path(registry)).read_text(encoding="utf-8")
            rows = ("  quay: {folder: Quay, category: work, repositories: [github.com/shelf/kit, github.com/shelf/one], workspaces: [aa11bb22, \"it's\"]}\n"
                    "  alder: {folder: Alder, category: work, repositories: [github.com/shelf/kit], workspaces: [aa11bb22]}\n")
            await side.write({registry: text.replace("projects:\n", f"projects:\n{rows}", 1)})
            found = await side.both(BINDINGS)
            assert found and all("quay, alder" in finding["detail"] or "alder, quay" in finding["detail"] for finding in found)
            assert side.records == {side.path(registry): side.records[side.path(registry)]} and side.records[side.path(registry)] > 0
            await side.write({registry: "projects: [not, a, mapping]\n"})
            await side.refused({"categories": [BINDINGS]}, "registry_skew")
            await side.refused({"categories": [PROJECT]}, "registry_skew")

    asyncio.run(scenario())
    assert side.told["served"] == 4


def place(root: Path, *paths: str) -> None:
    """Files beside the store, which no reader of pages takes."""
    for path in paths:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_bytes(b"x")


def test_like_names_are_told_as_python_tells_them(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", ""), "Shelf/Zinc 2.md": page("Zinc 2", ""), "Garden/tools/One.md": page("One", "")})
            assert await side.both(VARIANTS) == []
            await side.write({"Garden/hand-tools/A.md": page("A", ""), "Garden/hand_tools/B.md": page("B", ""), "Garden/Week 1-2/C.md": page("C", ""), "Garden/Week 12/D.md": page("D", ""),
                              "Garden/a-b.md": page("a-b", ""), "Garden/ab.md": page("ab", ""), "Garden/C/E.md": page("E", ""), "Garden/C++/F.md": page("F", ""),
                              "Garden/_kept/G.md": page("G", ""), "Garden/kept/H.md": page("H", ""), "Garden/\uff21pples.md": page("Apples", ""), "Garden/Apples.md": page("Apples", "")})
            managed = side.root / side.managed
            place(managed / "Bench", "Tools/a.txt", "tools/b.txt", "to-ols/c.txt", "TOOLS.txt", "tools.txt", "Caf\u00e9/a.png", "Cafe\u0301/b.png", "it's.txt", "its.txt", "Stra\u00dfe.pdf", "strasse.pdf",
                  "secrets/a.txt", "Secrets/b.txt", "x.tmp", "X.tmp", "x.png", "X.png", "clip.frames/1.png", "Clip.frames/2.png", "gone_/a.lock", "gone/a.txt", "---.txt", "___.txt", "---", "___")
            place(side.root, "Outside/One/a.txt", "Outside/one/b.txt", "Outside/O-ne/c.txt", "Outside/two words/a.txt", "Outside/two_words/b.txt", ".git/refs/A", ".git/refs/a",
                  f"{side.managed}Sources/Photo-s/a.jpg", f"{side.managed}Sources/Photos/b.jpg", f"{side.managed}Top-s/a.jpg", f"{side.managed}Tops/b.jpg")
            args = {"categories": [VARIANTS]}
            if not side.managed:
                # Without a managed folder the hidden files at the top can have a rule of their own.
                await side.refused(args, "page_unported")
                (side.root / ".git/refs/a").unlink()
            found = await side.both(VARIANTS)
            told = json.dumps(found, ensure_ascii=False)
            for words in ("collide after NFC and casefold", "differ by separators and include", "differ only by separators", "compatibility form", "preview the merge", "rename one of these by hand"):
                assert words in told, words
            assert "ecrets" not in told and ".tmp" not in told and "lip.frames" not in told and "gone_" not in told and "refs" not in told
            assert side.path("Garden/hand-tools/A.md") in side.records and side.path("Garden/ab.md") in side.records
            assert {finding["severity"] for finding in found} == {"error", "info"}
            # A number that Python calls a digit by a table of its own, and a letter that is new to one of the Pythons.
            place(managed / "Odd", "Part 1-\u00b2/a.txt", "Part 1\u00b2/a.txt")
            await side.refused(args, "name_unresolved")
            shutil.rmtree(managed / "Odd")
            place(managed / "Bench", "\U0001fae8 zebra.txt")
            place(managed / "New", "\U0001df25.txt")
            await side.refused(args, "name_unresolved")
            shutil.rmtree(managed / "New")
            await side.both(VARIANTS)
            (managed / "Bench/link").symlink_to(managed / "Bench/Tools")
            await side.refused(args, "vault_layout")
            (managed / "Bench/link").unlink()
            (managed / "Bench/\udcff.txt").write_bytes(b"x")
            await side.refused(args, "name_unresolved")

    asyncio.run(scenario())
    assert side.told["served"] == 6


def test_the_names_that_an_export_leaves_out_are_those_of_python(monkeypatch):
    """The state's copy of the names is as Python's rules have them, and misses none that a rule spells."""
    from types import CodeType

    from evermatter import vault_portability as portability

    rules = read_engine_audit_fields_state._variants()["export"]  # noqa: SLF001
    dropped = portability.ArtifactClass.DISPOSABLE_RUNTIME
    left_out = lambda path: portability.classify_artifact(path).artifact_class is dropped  # noqa: E731
    assert not left_out("Shelf/a.txt")
    shapes = [
        *(f"{name}/Shelf/a.txt" for name in rules["tops"]), *(f"Shelf/{name}/a.txt" for name in rules["parts"]),
        *(f"Shelf/{name}" for name in (*rules["parts"], *rules["names"])), *(f"Shelf/x{end}/a.txt" for end in rules["part_ends"]),
        *(f"Shelf/x{end}" for end in rules["ends"]), *(f"Shelf/{start}x{end}" for start, end in rules["framed"]),
    ]
    assert [path for path in shapes if not left_out(path)] == []
    known = {word for name in ("tops", "parts", "part_ends", "names", "ends") for word in rules[name]} | {word for pair in rules["framed"] for word in pair}

    def words(value) -> set[str]:
        if isinstance(value, CodeType):
            return set().union(*(words(item) for item in value.co_consts))
        if isinstance(value, (tuple, frozenset)):
            return set().union(*(words(item) for item in value))
        return {value} if isinstance(value, str) else set()

    checks = (portability._is_provider_log, portability._is_secret_or_credential, portability._is_temporary_or_lock,  # noqa: SLF001
              portability._is_generated_media_or_model, portability._is_hosted_runtime_state)  # noqa: SLF001
    spelled = set().union(*(words(check.__code__) - {check.__doc__} for check in checks))
    # A hidden name goes by the dot alone. The pieces of a name stand in the whole ones.
    missed = {word for word in spelled if word and not word.startswith(".") and word not in known and not any(word in name for name in known)}
    assert {word for word in missed if " " not in word and "<" not in word and not word.isidentifier()} == set(), missed


def test_the_advice_on_an_outside_name_is_told_as_python_tells_it(side):
    def advise(*rows) -> None:
        def write(writer) -> None:
            with writer.handle.transaction() as tx:
                for at, row in enumerate(rows):
                    value = row if isinstance(row, str) else json.dumps(dict(zip(("path", "kind", "suggested", "term"), row, strict=False)))
                    tx.execute("INSERT OR REPLACE INTO store_meta(key, value) VALUES (?, ?)", (f"{name_advice.KEY_PREFIX}{at:03}", value))
        projector.store_thread_runner(side.root, operation="test_name_advice")(write)

    async def scenario():
        async with serving():
            await side.write({"garden_tools/One.md": page("One", ""), "Garden Tools/Two.md": page("Two", ""), "\u00f5u's/Three.md": page("Three", "")})
            assert await side.both(ADVICE) == []
            (side.root / side.managed / "On disk").mkdir()
            one, held = side.path("garden_tools/One.md"), side.path("Garden Tools")
            await asyncio.to_thread(advise, (side.path("\u00f5u's/Three.md"), "folder", held, "\u00f5u's"), (one, "folder", held, "garden_tools"), (one, "folder", held, "again"),
                                    (one, "folder", side.path("garden_tools"), "same"), (one, "folder", side.path("Nowhere"), "x"), (one, "folder", side.path("On disk"), "x"),
                                    (side.path("Gone.md"), "folder", held, "x"), (side.path("Gone.md"), "vocabulary", "x", "y"), (one, "other", held, "x"), (one, "folder", held), "[]",
                                    (one, "folder", side.path("Garden Tools/Two.md"), "a page"))
            found = await side.both(ADVICE)
            assert len(found) == 3 and found[0]["meta"]["term"] != "again", found
            await asyncio.to_thread(advise, (one, "vocabulary", "x", "y"))
            await side.refused({"categories": [ADVICE]}, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == 4


# --- Relations -------------------------------------------------------------------------------

OWNER = audit.OWNER_RELATION_MISSING
RELATIONS = "relation_registry"
SHARE = audit.RELATION_GENERIC_SHARE_CATEGORY
OWN_RELATIONS = (
    "schema_version: 1\nextensions:\n"
    "  garden.grows_near: {parent: relates_to, description: Two plants share a bed., direction: symmetric, aliases: [shares bed with]}\n"
    "  garden.once_near: {parent: relates_to, description: An older word., direction: symmetric, status: deprecated, replaced_by: garden.grows_near}\n"
)


def entity(title: str, fields: str = "", body: str = "", kind: str = "person") -> str:
    return f"---\ntype: entity\nentity_type: {kind}\nstatus: active\n{fields}---\n\n# {title}\n\n## Summary\n\nA figure in a book.\n\n{body}"


async def folded(side) -> None:
    def fold() -> None:
        working_set_index.WorkingSetIndex(side.root).rebuild()
        context_catalogue.ContextCatalogue(side.root).rebuild()
    await asyncio.to_thread(fold)


def test_a_missing_relation_to_the_owner_is_told_as_python_tells_it(side):
    people = "Entities/People"

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({f"{people}/Cedar.md": entity("Cedar", "relationship: friend\n")})
            await folded(side)
            assert await side.both(OWNER) == [], "without the owner's page nothing is asked"
            owner = side.path(f"{people}/Birch")
            relation = "## Relations\n\n- {} [[{}]]\n"
            await side.write({
                f"{people}/Birch.md": entity("Birch \"B\"", "self: true\nrelationship: me\n", relation.format("parent_of", side.path(f"{people}/Alder"))),
                f"{people}/Alder.md": entity("Alder", "relationship: daughter\n"),
                f"{people}/Elm.md": entity("Elm", "relationship: friend\n", relation.format("friend_of", owner)),
                f"{people}/Hazel.md": entity("Hazel", "relationship: '  Neighbour   from  STRASSE '\n", f"See [[{owner}]].\n"),
                f"{people}/Rowan.md": entity("Rowan", f"relationship: {'long words ' * 12}\n", relation.format("relates_to", owner)),
                f"{people}/Yew.md": entity("Yew"), f"{people}/Oak.md": entity("Oak", "relationship: friend\n").replace("active", "archived"),
                f"{people}/Pine.md": entity("Pine", "relationship: friend\n").replace("active", "hatching"),
                "Entities/Concepts/Moss.md": entity("Moss", "relationship: friend\n", kind="concept"),
            })
            await folded(side)
            found = await side.both(OWNER)
            assert [Path(finding["path"]).stem for finding in found] == ["Cedar", "Hazel", "Pine", "Rowan"]
            assert owner + ".md" in side.records
            # A relation that only the vault's own registry has is one too.
            await side.write({"_Schema/relation-registry.yaml": OWN_RELATIONS,
                              f"{people}/Cedar.md": entity("Cedar", "relationship: friend\n", relation.format("garden.grows_near", owner))})
            await folded(side)
            assert len(await side.both(OWNER)) == 3
            await side.write({f"{people}/Second.md": entity("Second", "self: true\n")})
            await folded(side)
            assert await side.both(OWNER) == [], "two pages with the mark name no owner"
            await side.refused({"categories": [OWNER]}, "index_missing", store=lambda store: {**store, "files": {
                name: held for name, held in store["files"].items() if name != context_catalogue.SIDECAR_NAME}})

    asyncio.run(scenario())
    assert side.told["served"] == 8


def test_the_relations_that_the_pages_write_are_checked_as_python_checks_them(side):
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Zinc.md": page("Zinc", ""), "Shelf/Brass.md": page("Brass", "## Relations\n\n- supports [[Zinc]]\n")})
            assert await side.both(RELATIONS) == []
            rows = ("## Relations\n\n- shines_on [[Zinc]]\n- shines-on [[Zinc]]\n- Shines On [[Zinc]]\n- supports [[Zinc]]\n- lifts:\n- garden.grows_near [[Zinc]]\n- garden.once_near [[Zinc]]\n"
                    "- shares-bed-with [[Zinc]]\n- core.supports [[Zinc]]\n- core.shines [[Zinc]]\n\n## More\n\n- casts: [[Zinc]] and more\n- casts [[Zinc]] and more\n- Supports [[Zinc]]\n\n"
                    "## Decision\n- id: first\n- relations: polishes: [[Zinc]]; supports: [[Zinc]]; bare [[Zinc]]\n\nWe keep it.\n\n## Decision\n- relations: it's: [[Zinc]]\n\nWe keep it too.\n")
            await side.write({"Shelf/Copper.md": page("Copper", rows), "Shelf/A tin.md": page("A tin", "## Relations\n\n- holds_up [[Zinc]]\n- holds_up [[Brass]]\n")})
            before = await side.both(RELATIONS)
            assert {finding["meta"]["code"] for finding in before} == {"unregistered"} and len(before) > 7, before
            await side.write({"_Schema/relation-registry.yaml": OWN_RELATIONS})
            after = await side.both(RELATIONS)
            assert "deprecated" in {finding["meta"]["code"] for finding in after}, after
            assert side.path("_Schema/relation-registry.yaml") in side.records
            await side.write({"_Schema/relation-registry.yaml": OWN_RELATIONS + "  Bad Key: {parent: relates_to, colour: red}\nmore: 1\n"})
            damaged = await side.both(RELATIONS)
            assert {"error"} <= {finding["severity"] for finding in damaged} and len(damaged) > len(after)

    asyncio.run(scenario())
    assert side.told["served"] == 8


def test_the_share_of_generic_relations_is_counted_as_python_counts_it(side, monkeypatch):
    now = dt.datetime(2031, 5, 4, 12, 30, 15, 250, tzinfo=dt.UTC)
    monkeypatch.setattr(relation_census, "_cohort_now", lambda: now)

    def record(number: int, *generic, days: float = 1, edges=None, **fields) -> str:
        ends = {"source": "a", "target": "b", "source_path": side.path("Shelf/Zinc.md"), "target_path": side.path("Shelf/Brass.md")}
        added = [{"identity": f"{number}-{at}", **ends, "relation": "relates_to", "origin": "markdown_relation", "generic": one,
                  "endpoint_class": "note_to_entity", "reason": None, "reason_recorded": False} for at, one in enumerate(generic)] if edges is None else edges
        value = {"version": 1, "operation_id": f"op-{number}", "server_at": (now - dt.timedelta(days=days)).isoformat(), "path": side.path("Shelf/Zinc.md"),
                 "after_hash": "0", "added_edges": added, "identity_coverage": {"unavailable_facts": 0}, **fields}
        return f"\n## [2031-05-03] edit | Shelf/Zinc\n\nWhy: a \u00f5 word.\n- a point\n\n```exomem-operation-v1\n{json.dumps(value, ensure_ascii=False, sort_keys=True)}\n```\n"

    async def logged(*records: str, name: str = "log.md") -> list[dict]:
        await side.write({name: "# Log\n\nWhat was done.\n\n---\n" + "".join(records)})
        return await side.both(SHARE)

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Zinc.md": page("Zinc", ""), "Shelf/Brass.md": page("Brass", "")})
            assert await logged() == []
            assert await logged(record(1, False, False)) == []
            assert await logged(record(1, *[False] * 17, True, True, True)) == [], "the share itself asks for nothing"
            assert await logged(record(1, True, True, days=40)) == [], "an older edge does not count"
            found = await logged(record(1, True, False, None), record(2, True, days=30), record(2, False, days=3), record(3, True, days=-1),
                                 record(4, True, server_at="x", after_hash=None).replace('"server_at": "x"', '"server_at": null'), record(5, True, after_hash=None),
                                 record(6, edges=[{"identity": 1}]), record(7, True, path=side.path("Gone/Page.md")), record(8, identity_coverage={"unavailable_facts": 2}),
                                 "\n## [2031-05-02] edit | Shelf/Brass\n\nplain\n", "\n## A heading\n\ntext\n", "\n## [2031-05-02] edit without a bar\n")
            assert len(found) == 1 and found[0]["meta"]["measurement"]["denominator"] > 2, found
            assert side.path("log.md") in side.records
            archived = await logged(record(20, True, True, False), name="_archive/logs/log-2031-01.md")
            assert archived[0]["meta"]["measurement"]["denominator"] > found[0]["meta"]["measurement"]["denominator"]
            for text in ("\ntext\n---\n", "\n<pre>\n## [a] b | c\n</pre>\n", "\n```\nopen\n", "\n ## [a] b | c\n", "\n## [a] b | c #\n", record(9, server_at="2031-05-03")):
                await side.write({"log.md": "# Log\n" + text})
                await side.refused({"categories": [SHARE]}, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == 12


def test_the_pages_that_lead_nowhere_are_those_that_python_finds(side):
    debt = "relation_debt"
    note = lambda title, body="It cools slowly.\n", **front: page(title, body, **front)  # noqa: E731
    owing = {
        "Shelf/Zinc.md": note("Zinc"), "Shelf/Loud.md": note("Loud", type="  INSIGHT "), "Entities/Concepts/Moss.md": entity("Moss", kind="concept"),
        "Shelf/In code.md": note("In code", "`[[Shelf/Zinc]]`\n\n```\n[[Shelf/Zinc]]\n```\n\n[A page](Zinc.md)\n"),
        "Shelf/No target.md": note("No target", "## Relations\n\n- supports\n- supports:\n"), "Shelf/Sources.md": note("Sources", sources=["[[Shelf/Zinc]]"]),
        # A status that no registry has, or that is no text, leaves a page live.
        "Shelf/Hatching.md": note("Hatching", status="hatching"), "Shelf/Seven.md": note("Seven", status=7),
        # A tag counts as it is written, and only in a list. The names of the listings do too.
        "Shelf/Tag text.md": note("Tag text", tags="hub"), "Shelf/Marked.md": note("Marked", tags=["#hub", " hub", 7, None, "hubs"]), "Shelf/Deep/INDEX.md": note("Listing"),
        "Shelf/Hub page.md": note("Hub page"), "Shelf/A.md.md": note("Twice named"), "Shelf/Empty.md": note("Empty", ""),
    }
    resting = {
        "Shelf/Linked.md": note("Linked", "See [[Shelf/Zinc|it]].\n"), "Shelf/Broken.md": note("Broken", "See [[No such page]].\n"),
        "Shelf/Typed.md": note("Typed", "## Relations\n\n- supports [[Shelf/Zinc]]\n"), "Shelf/Row.md": note("Row", "## Claim\n- relations: supports: Zinc\n\nOak lasts.\n"),
        "Shelf/Own.md": note("Own", "- shares bed with [[Shelf/Zinc]]\n"),
        "Shelf/Archived.md": note("Archived", status="archived"), "Shelf/Draft.md": note("Draft", status="draft"), "Shelf/Shelf-Architecture.md": note("Shelf architecture"),
        "Shelf/Tagged.md": note("Tagged", tags=["oak", "HUB"]), "Shelf/index.md": note("Listing"), "Shelf/log.md": note("Log"), "Shelf/Typeless.md": "---\ntitle: Typeless\n---\nx\n",
        "Sources/Notes/Raw.md": note("Raw", type="source"), "_archive/Old.md": note("Old"),
    }

    # A link that a code span over some lines holds is none, and a row of a relation around it can still be one.
    spanned = {f"Shelf/Spanned {at}.md": note(f"Spanned {at}", body) for at, body in enumerate((
        "`one\n- supports: [[Shelf/Zinc]]\ntwo`\n", "## Relations\n\n`one\n- supports [[Shelf/Zinc]]\ntwo`\n",
        "## Relations\n\n`one\n- zigzags_to [[Shelf/Zinc]]\ntwo`\n", "## Claim\n- relations: `supports: [[Shelf/Zinc]]`\n\nOak lasts.\n", "x `[[Shelf/Zinc]] y\n"))}

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write(spanned)
            await side.both(debt)
            await side.write(dict.fromkeys(spanned, note("Gone", status="archived")))
            await side.write(owing | resting)
            found = await side.both(debt)
            assert {finding["path"] for finding in found} - {side.path(name) for name in owing} <= {finding["path"] for finding in found if "Anvil" in finding["path"]}, found
            missed = {side.path(name) for name in owing} - {finding["path"] for finding in found}
            assert not missed, missed
            assert all(finding["meta"]["signal_version"] and set(finding["meta"].values()) >= {0} for finding in found), found
            # Python reads the status of such a page in the registry that it names, which the frame does not have.
            await side.write({"Shelf/Scoped.md": note("Scoped", status="hatching", registry_scope="quay")})
            await side.refused({"categories": [debt]}, "page_unported")
            await side.write({"Shelf/Scoped.md": note("Scoped", status="archived")})
            # A word of the vault's own registry is a relation, by each of its spellings.
            await side.write({"_Schema/relation-registry.yaml": OWN_RELATIONS, "Shelf/Zinc.md": note("Zinc", "## Relations\n\n`one\n- garden.grows_near [[Shelf/Linked]]\ntwo`\n")})
            assert len(await side.both(debt)) == len(found) - 1
            assert side.path("_Schema/relation-registry.yaml") in side.records
            await side.same({"categories": [debt, TAGS, RELATIONS]})
            # A page that a corrected Source replaced has no finding.
            await side.write({"Shelf/Loud.md": note("Loud", exomem_id=OLD_ID)})
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{OLD_ID}.json").write_text("{}")
            assert len(await side.both(debt)) == len(found) - 2
            rules = access.access_config_path(side.root)
            rules.parent.mkdir(parents=True, exist_ok=True)
            rules.write_text("readonly:\n  - Shelf/\n")
            await side.refused({"categories": [debt]}, "governance")
            rules.unlink()
            await side.refused({"categories": [debt]}, "bad_frame", state=lambda state: {name: sent for name, sent in state.items() if name != "search"})
            blind = lambda state: {**state, "audit": {**state["audit"], "fields": {**state["audit"]["fields"], "debt": None}}}  # noqa: E731
            await side.refused({"categories": [debt]}, "registry_skew", state=blind)

    asyncio.run(scenario())
    assert side.told["served"] == 9


def test_the_frame_carries_the_parts_that_the_named_checks_read(side):
    """Each check is served by the frame that is made for it alone."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Zinc.md": page("Zinc", "- shines_on [[Brass]]\n", tags=["Oak", "oak"], project="quay"), "Entities/People/Elm.md": entity("Elm", "relationship: friend\n")})
            await folded(side)
            for category in sorted(read_engine_audit_fields_state.CATEGORIES - {SHARE}):
                side.asked = {category}
                await side.same({"categories": [category]})

    asyncio.run(scenario())
    assert side.told["served"] == len(read_engine_audit_fields_state.CATEGORIES) - 1


# --- The corpus ------------------------------------------------------------------------------


def test_the_corpus_is_the_one_that_python_reads(side):
    layer = Path(ownership.layer_folders()[0]).name

    def tagged(at: int, **front) -> str:
        return page(f"Page {at}", "", tags=[f"Oak {at % 2}", f"oak-{at % 2}"] if at % 3 else [f"OAK_{at % 2}"], **front)

    async def scenario():
        async with serving():
            await side.write({
                "Shelf/zz/Last.md": tagged(1), "Shelf/Cafe\u0301.md": tagged(2), "Shelf/Ärm.md": tagged(4), "Zinc.md": tagged(5),
                "Shelf/Twice.md.md": tagged(7), "_archive/Old.md": tagged(8), "_trash/Gone.md": tagged(8), "Shelf/_archive/Older.md": tagged(8),
                "Shelf/No end.md": "---\ntags: [oak 1, Oak 1]\n---", "Shelf/Empty.md": "", "Shelf/Windows.md": "---\r\ntags:\r\n\r\n- oak 0\r\n- Oak 0\r\n---\r\nb",
                "Shelf/Mark.md": "\ufeff---\ntags: [oak_0]\n---\nb",
                "Shelf/Two marks.md": "\ufeff\ufeff---\ntags: [no such]\n---\nb", "Shelf/Open.md": "---\ntags: [No such]\nb\n",
                "Shelf/.A.parts/part-1.md": headed("part_of: x\ntags: [part 0, Part 0]"),
                "Shelf/.A.parts/other.md": headed("part_of: x\ntags: [oAk 0]"), "Shelf/Rule.md": "\n---\ntags: [oAK 0]\n---\n",
            })
            await side.bytes_written("Shelf/Bytes.md", b"\xff\xfe---\ntags: [oak 0]\n---\n")
            stored = await side.same({"categories": [TAGS, PROJECT], "detail": "full"})
            named = json.dumps(stored, ensure_ascii=False)
            assert "Shelf/No end.md" in named and "Shelf/Windows.md" in named and "Shelf/.A.parts/other.md" in named
            assert not any(left in named for left in ("part-1", "no such", "No such", "Bytes", "_archive", "_trash"))
            managed = side.root / side.managed
            (managed / "Shelf/.hidden/deep").mkdir(parents=True, exist_ok=True)
            strays = {
                f"{layer}/Loose.md": tagged(1), f"{layer}/b/Loose.md": tagged(2), f"{layer}/a/Loose.md": tagged(4), "Shelf/.hidden/Dot.md": tagged(5),
                "Shelf/.hidden/deep/Dot.md": tagged(7), "Shelf/.dot.md": tagged(1), "Shelf/.LOUD.MD": tagged(2), "Shelf/.twice.md.md": tagged(4),
                "Shelf/.bytes.md": b"\xff", "Shelf/.copy.sync-conflict-1.md": tagged(8), "Shelf/.md": tagged(8), "Shelf/.hidden/notes.txt": "x",
                ".obsidian/Plug.md": tagged(4), "_Imports/Staged.md": tagged(5),
            }
            for rel, text in strays.items():
                (managed / rel).parent.mkdir(parents=True, exist_ok=True)
                (managed / rel).write_bytes(text if isinstance(text, bytes) else text.encode())
            (managed / "Shelf/.folder.md").mkdir()
            (managed / "Shelf/.folder.md/Inside.md").write_text(tagged(1), encoding="utf-8")
            (managed / "Shelf/.linked.md").symlink_to(managed / "Shelf/.hidden/Dot.md")
            named = json.dumps(await side.same({"categories": [TAGS], "detail": "full"}), ensure_ascii=False)
            assert "Shelf/.hidden/deep/Dot.md" in named and ".LOUD.MD" in named and "Shelf/.twice.md.md" in named
            # A page file with a plain name is the store's to know, and nobody walks an application's own folder.
            assert "Staged" not in named and ("Plug" in named) == bool(side.managed)
            # A folder can have the name of a page.
            assert "Shelf/.folder.md/Inside.md" in named
            assert [left for left in ("linked", "sync-conflict", ".bytes") if left in named] == []
            # The store holds the pages: an edit beside it and a file that is gone change nothing.
            (managed / "Zinc.md").write_text(tagged(4), encoding="utf-8")
            (managed / "Shelf/zz/Last.md").unlink()
            assert await side.same({"categories": [TAGS], "detail": "full"})
            unread = managed / "Shelf/.unread.md"
            os.mkfifo(unread)
            assert await side.same({"categories": [TAGS]}), "a pipe is no page"
            unread.unlink()
            # A folder of parts has a dot at its start, or a name that raw protection gives. Another one holds pages.
            await side.write({"Shelf/A.parts/part-1.md": headed("part_of: x\ntags: [OAK 0]")})
            assert side.path("Shelf/A.parts/part-1.md") in json.dumps(await side.same({"categories": [TAGS], "detail": "full"}))

    asyncio.run(scenario())
    assert side.told["served"] == 5


# --- What goes back --------------------------------------------------------------------------


def test_every_other_call_goes_back_by_name(side, monkeypatch):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "", tags=["Oak", "oak"])})
            asked = {"categories": [TAGS]}
            for args in ({}, {"categories": None}, {"categories": []}, {"categories": "tag_inconsistency"}, {"categories": [TAGS, "name_drift"]},
                         {"categories": ["no_such"]}, {**asked, "detail": "brief"}, {**asked, "detail": None}, {**asked, "legacy_sample_limit": True},
                         {**asked, "legacy_sample_limit": -1}, {**asked, "legacy_sample_limit": 51}, {**asked, "legacy_sample_limit": None}, {**asked, "today": "x"}):
                await side.refused(args, "args_unported")
            for limit in (0, 5, 50):
                await side.same({**asked, "legacy_sample_limit": limit})
            await side.same({"categories": [TAGS, PROJECT, TAGS]})
            await side.refused(asked, "not_owner", principal=lambda who: {**who, "is_owner": False})
            await side.refused(asked, "bad_frame", state=lambda state: {"read": state["read"]})
            held = lambda **changed: lambda state: {**state, "read": {**state["read"], "vault": {**state["read"]["vault"], **changed}}}  # noqa: E731
            await side.refused(asked, "governance", state=held(policy_empty=False))
            await side.refused(asked, "file_mode", state=held(store_mode=False))
            await side.refused(asked, "vault_layout", state=held(layout="unmanaged"))
            await side.refused(asked, "connector_boundary", principal=lambda who: {**who, "unrestricted": False})
            await side.refused(asked, "deadline", budget_ms=lambda _budget: 1)
            blind = lambda state: {**state, "audit": {**state["audit"], "fields": {**state["audit"]["fields"], "projects": None}}}  # noqa: E731
            await side.refused({"categories": [PROJECT]}, "registry_skew", state=blind)

    asyncio.run(scenario())
    assert side.told["served"] == 4


@pytest.mark.parametrize("rule", ["access", "governance"])
def test_a_rule_that_comes_during_the_call_leaves_the_audit_to_python(side, engine, rule):  # noqa: F811
    """The engine is stopped where it lists the receipts of the corrections, after it let the request in."""
    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "", tags=["Oak", "oak"]), "Shelf/Brass.md": page("Brass", "")})
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            for at in range(20_000):
                (receipts / f"note {at}.txt").touch()
            rules = access.access_config_path(side.root) if rule == "access" else policy.governance_root(side.root) / "rules" / "shelf.yaml"

            async def interrupted(asked: dict) -> read_engine_client.EngineReply | None:
                # The listing is kept while the folder does not change.
                (receipts / "note 0.txt").rename(receipts / "note.txt")
                (receipts / "note.txt").rename(receipts / "note 0.txt")
                frame = await asyncio.to_thread(side.frame)
                with review.held_at(receipts, engine[0]) as reached:
                    asking = asyncio.create_task(asyncio.to_thread(side.engine.request, "audit", asked, **frame))
                    during = await asyncio.to_thread(reached)
                    if during:
                        rules.parent.mkdir(parents=True, exist_ok=True)
                        rules.write_text("excluded:\n  - Shelf/\n")
                served = await asking
                return served if during else None

            # An export leaves out some of the protected files, by a rule that only Python has.
            await side.refused({"categories": ["path_variants"]}, "page_unported")
            for asked in ({"categories": [TAGS]}, {"categories": [SHARE]}):
                await side.same(asked)
                for _ in range(20):
                    if served := await interrupted(asked):
                        break
                assert served and (served.status, served.reason) == ("not_served", "governance"), (asked, served)
                rules.unlink()
                if rule == "governance":
                    rules.parent.rmdir()

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_saved_page_that_waits_for_its_rows_is_read_or_goes_back(side):
    """The checks of the text read the store. Those of the relations read rows that the page does not have yet."""
    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({"Shelf/Zinc.md": page("Zinc", "", tags=["Oak", "oak"])})
            await side.same({"categories": [TAGS, RELATIONS, SHARE]})
            await asyncio.to_thread(fail_derivation, side, side.path("Shelf/Zinc.md"))
            assert (await side.same({"categories": [TAGS]}))["findings"]
            for category in (RELATIONS, SHARE):
                await side.refused({"categories": [TAGS, category]}, "derivation_behind")

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_file_with_two_names_or_on_another_mount_is_no_guess(side, engine, runtime_dir, tmp_path):  # noqa: F811
    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "", tags=["Oak"])})
            hung = side.root / side.managed / "Shelf/.hung"
            elsewhere = tmp_path / "elsewhere"
            for folder in (hung, elsewhere):
                folder.mkdir()
            asked = {"categories": [TAGS]}
            (elsewhere / "Loose.md").write_text(headed("tags: [oak]"), encoding="utf-8")
            os.link(elsewhere / "Loose.md", hung / "Twin.md")
            await side.same(asked)
            (elsewhere / "Loose.md").unlink()
            assert (await side.same(asked))["findings"], "with one name it is a page"
            (hung / "Twin.md").rename(elsewhere / "Loose.md")
            enter = ["unshare", "-Urm"]
            if shutil.which("unshare") is None or subprocess.run([*enter, "true"], capture_output=True, timeout=30, check=False).returncode:
                pytest.skip("this machine lets no test make a mount of its own (`unshare -Urm`)")
            address = runtime_dir / "mounted-audit.sock"
            started = [engine[0].args[0], "--socket", address, "--memory-grant-bytes", "1", "--watch-stdin"]
            process = subprocess.Popen([*enter, "sh", "-ec", 'mount --bind "$1" "$2"; shift 2; exec "$@"', "sh", elsewhere, hung, *started], stdin=subprocess.PIPE)
            try:
                ends = time.monotonic() + 60
                while not address.exists():
                    assert process.poll() is None and time.monotonic() < ends, "the engine did not start"
                    await asyncio.sleep(0.01)
                side.engine = read_engine_client.ReadEngineClient(address, **PATIENT)
                side.engine.reopen_store(1)
                await side.refused(asked, "vault_layout")
            finally:
                process.stdin.close()
                process.wait(timeout=60)

    asyncio.run(scenario())
    assert side.told == {"served": 2, "vault_layout": 1}


# --- The drawn calls -------------------------------------------------------------------------


def test_the_drawn_calls_come_from_the_seed_alone_and_are_answered(side):
    def drawn(seed: int, count: int) -> list[dict]:
        store = side.root / "no such store"
        return list(itertools.islice(drawn_audit_fields.draw(random.Random(seed), side.root, store), count))

    many = drawn(7, 1500)
    assert many == drawn(7, 1500) != drawn(8, 1500)
    assert len({json.dumps(args) for args in many}) >= 1000
    assert {args.get("legacy_sample_limit") for args in many} == {None, *range(audit.MAX_LEGACY_SAMPLE_LIMIT + 1)}
    assert {category for args in many for category in args["categories"]} == set(drawn_audit_fields.CATEGORIES)

    async def scenario():
        async with serving() as client:
            await side.opened(client)
            await side.write({
                "Shelf/Zinc.md": page("Zinc", "## Relations\n\n- shines_on [[Brass]]\n", tags=["Oak", "oak"]), "Shelf/Brass.md": page("Brass", ""),
                "Shelf/Week_1.md": page("Week", ""), "Shelf/week 1.md": page("Week again", ""),
                "Entities/People/Birch.md": entity("Birch", "self: true\n"), "Entities/People/Elm.md": entity("Elm", "relationship: friend\n"),
            })
            await folded(side)
            for args in many[:25]:
                await side.same(args)

    # The census has the time of the call in its reply, so the two sides get one clock.
    now = dt.datetime(2031, 5, 4, 12, 30, tzinfo=dt.UTC)
    with pytest.MonkeyPatch.context() as fixed:
        fixed.setattr(relation_census, "_cohort_now", lambda: now)
        asyncio.run(scenario())
    assert side.told["served"] == 25
