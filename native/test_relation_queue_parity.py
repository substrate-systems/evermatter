"""Compare the engine's queue of relations to accept with Python's: `op_review_memory` in the mode `relation-queue`.

Python is the oracle, on the same vault. A reply must be the same text, with the keys in Python's order at every depth.
No page here has an identity unless its case says so: in a vault that reads from its store, Python answers `warming` as
soon as a page of the reply has one, and the engine then goes back.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import importlib
import json
import os
import random
from pathlib import Path

import pytest
import test_read_page_parity as reads
import test_review_parity as reviews
import yaml
from read_conformance import drawn_relation_queue, drawn_reviews
from test_read_page_parity import (
    PATIENT,
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_relation_suggest_parity import REGISTRY, relation
from test_review_queue_parity import shelf_of_connections
from test_search_parity import serving

from evermatter import (
    access,
    init,
    layout,
    lifecycle_statuses,
    read_engine_client,
    read_engine_review_state,
    review_state,
    sensing_llm,
    source_corrections,
)
from evermatter.governance import policy
from evermatter.vault_store import derivation

pytestmark = pytest.mark.timeout(400)

# The shared fixtures of `tests/`, as `test_review_parity` holds them.
for _name, _held in vars(reviews.conftest).items():
    if isinstance(_held, type(reviews.conftest._isolate_state_root)):
        globals().setdefault(_name, _held)

QUEUE = {"mode": "relation-queue"}
COUNTED = {**QUEUE, "limit": 0}
IDS = [f"0f8fad5b-d9cb-469f-a165-7086772895{at:02x}" for at in range(16)]


class Side(reviews.Side):
    """The two answers to the queue, with the part of the frame that it reads."""

    def frame(self) -> dict:
        frame = super().frame()
        for name, (module, function) in drawn_reviews.KINDS["relation_queue"].state.items():
            frame["state"][name] = getattr(importlib.import_module(module), function)(self.root)
        return frame


@pytest.fixture(params=list(reviews.LAYOUTS))
def side(request, tmp_path, monkeypatch, coordinator_url, engine):  # noqa: F811
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", init.Layout(request.param))
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    engine_client = read_engine_client.ReadEngineClient(engine[1], **PATIENT)
    engine_client.reopen_store(1)
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        yield Side(root, engine_client, reviews.LAYOUTS[request.param])


page = reviews.page


def without(front: str, body: str = "text\n") -> str:
    return f"---\ntype: insight\n{front}\n---\n\n{body}"


def part(**change):
    """A request whose part `relations` says something else."""
    def changed(state: dict) -> dict:
        review = state["review"]
        return {**state, "review": {**review, "relations": {**review["relations"], **change}}}
    return changed


# --- The pages that count --------------------------------------------------------------------


def test_the_counts_of_the_vault_are_pythons(side):
    async def scenario():
        async with serving():
            for limit in (None, 0, 1, 50, -3):
                reply = await side.same({**QUEUE, "limit": limit})
                assert not reply["pages_truncated"] and reply["coverage"]["relation_scan_complete"]
            pages = shelf_of_connections()
            pages |= {
                "Shelf/caf\u00e9 bench.md": page("Lower", "[[Shelf/CAFE\u0301 Bench]] [[shelf/zinc]]\n"),
                "Shelf/Odd tags.md": without("tags: [3, null, ' #hub']"), "Shelf/Text tag.md": without("tags: hub"),
                "Shelf/log.md": page("Log", "text\n"), "Shelf/Other status.md": without("status: laid-up"),
                "Shelf/Blank status.md": without("status: '  '"), "Shelf/Number status.md": without("status: 7"),
                "Evidence/Notes/Kept.md": page("Kept", "text\n"),
            }
            await side.write(pages)
            before = await side.same(COUNTED)
            for limit in (-1, -100):
                assert await side.same({**QUEUE, "limit": limit}) == before
            # A file that the store does not hold is no page of the graph, and neither is one that is no text.
            (side.root / side.managed / "Shelf/.hidden").mkdir()
            (side.root / side.managed / "Shelf/.hidden/Loose.md").write_text(page("Loose", "[[Shelf/Zinc]]"))
            (side.root / side.managed / "Shelf/.hidden/Bytes.md").write_bytes(b"\xff\xfe")
            os.link(side.root / side.managed / "Shelf/.hidden/Loose.md", side.root / side.managed / "Shelf/.hidden/Twin.md")
            assert await side.same(COUNTED) == before
            assert side.recorded >= {side.path("Shelf/Zinc.md"), side.path("Shelf/Unit.md")} and len(side.recorded) == before["coverage"]["eligible_pages"]
            return before

    reply = asyncio.run(scenario())
    counted = {name: count for name, count in reply["coverage"].items() if not name.startswith("relation_") and name != "definitions_unavailable_pages"}
    assert all(counted.values()) and reply["pages_truncated"] and not reply["coverage"]["relation_scan_complete"], reply
    assert list(reply)[-3:] == ["mode", "mutated", "retryable"]
    assert side.told["served"] == 9


def test_a_page_whose_definitions_are_missing_counts_twice_and_is_never_measured(side):
    pages = {
        "Shelf/Zinc.md": page("Zinc", "text\n"),
        "Shelf/Absent.md": without("registry_scope: quay", "[[Shelf/Zinc]]\n"),
        "Shelf/Absent live.md": without("registry_scope: quay\nstatus: Active"),
        "Shelf/Absent draft.md": without("registry_scope: quay\nstatus: draft"),
        "Shelf/Absent number.md": without("registry_scope: 7"),
        "Shelf/Shared.md": without("registry_scope: public", "[[Shelf/Zinc]]\n"),
        "Shelf/Shared odd.md": without("registry_scope: public\nstatus: laid-up"),
        "Shelf/Shared null.md": without("registry_scope: null"),
    }

    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": pages["Shelf/Zinc.md"]})
            assert (await side.same(COUNTED))["coverage"]["definitions_unavailable_pages"] == 0
            await side.write(pages)
            counted = await side.same(COUNTED)
            # Only the page's own registry could class this status, and Python answers with an error.
            await side.write({"Shelf/Absent odd.md": without("registry_scope: quay\nstatus: laid-up")})
            with pytest.raises(lifecycle_statuses.ClassificationUnavailable):
                side.python(COUNTED)
            await side.refused(COUNTED, "page_unported")
            return counted

    coverage = asyncio.run(scenario())["coverage"]
    assert (coverage["eligible_pages"], coverage["definitions_unavailable_pages"], coverage["connected_pages"]) == (7, 3, 1), coverage


def test_a_replaced_source_is_no_page_of_the_queue(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Old.md": page("Old", "text\n", exomem_id=IDS[0]), "Shelf/New.md": page("New", f"For {IDS[0]}.\n")})
            assert (await side.same(COUNTED))["coverage"]["eligible_pages"] == 2
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{IDS[0]}.json").write_text("{}")
            assert (await side.same(COUNTED))["coverage"]["eligible_pages"] == 1

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_graph_that_is_off_is_told_as_python_tells_it(side, monkeypatch):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "[[Shelf/Ash]]\n"), "Shelf/Ash.md": page("Ash", "text\n")})
            with monkeypatch.context() as off:
                off.setenv("EVERMATTER_DISABLE_GRAPH_INDEX", "1")
                for limit in (None, 0, 3):
                    reply = await side.same({**QUEUE, "limit": limit})
                    assert reply["status"] == "unavailable" and reply["retryable"] and not side.recorded

    asyncio.run(scenario())
    assert side.told["served"] == 3


# --- What the engine leaves to Python --------------------------------------------------------


def test_every_other_caller_and_argument_stays_with_python(side, monkeypatch):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "text\n")})
            await side.same({**COUNTED, "path": None, "state": None})
            for more in ({"limit": 2.5}, {"limit": "3"}, {"limit": True}, {"state": "all"}, {"path": "Shelf/Zinc.md"}, {"query": "x"}, {"unknown": 1}):
                await side.refused({**COUNTED, **more}, "args_unported")
            who = lambda **change: lambda principal: {**principal, **change}  # noqa: E731
            await side.refused(COUNTED, "not_owner", principal=who(is_owner=False))
            await side.refused(COUNTED, "connector_boundary", principal=who(unrestricted=False))
            await side.refused(COUNTED, "deadline", budget_ms=lambda _budget: 1)
            await side.refused(COUNTED, "registry_skew", state=part(overlays=[]))
            await side.refused(COUNTED, "bad_frame", state=part(unknown=1))
            await side.refused(COUNTED, "bad_frame", state=lambda state: {**state, "review": read_engine_review_state.review_frame_state()})
            with monkeypatch.context() as reading:
                reading.setattr(sensing_llm, "active_instruments", lambda: {"one": object()})
                await side.refused(COUNTED, "not_ported")
            with monkeypatch.context() as moved:
                moved.setattr(layout, "former_folder", lambda: "shelf")
                await side.refused(COUNTED, "upkeep_due")
            rules = access.access_config_path(side.root)
            rules.parent.mkdir(parents=True, exist_ok=True)
            rules.write_text("readonly:\n  - Shelf/\n")
            await side.refused(COUNTED, "governance")

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_page_that_the_engine_cannot_read_stays_with_python(side, monkeypatch):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "text\n")})
            await side.same(COUNTED)
            await side.write({"Shelf/Dated.md": without("status: 2026-01-02")})
            await side.refused(COUNTED, "page_unported")
            await side.write({"Shelf/Dated.md": page("Dated", "text\n")})
            await side.same(COUNTED)
            with monkeypatch.context() as parked:
                parked.setattr(derivation, "drain", lambda *_a, **_k: None)
                await asyncio.to_thread(reads.save, side.root, side.path("Shelf/Fresh.md"), page("Fresh", "x"))
                await reads.landed(side.root, side.path("Shelf/Fresh.md"))
                assert reads.underived(side.root, side.path("Shelf/Fresh.md")), "the case has a page that its index has not reached"
                await side.refused(COUNTED, "derivation_behind")

    asyncio.run(scenario())
    assert side.told["served"] == 2


@pytest.mark.parametrize("rule", ["access", "governance"])
@pytest.mark.parametrize("asked", [COUNTED, QUEUE], ids=["counted", "queue"])
def test_a_rule_that_comes_during_the_call_leaves_it_to_python(side, engine, rule, asked):  # noqa: F811
    """The engine stands still where it lists the receipts of the corrections, after it let the request in."""
    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "[[Shelf/Ash]]\n"), "Shelf/Ash.md": page("Ash", "text\n")})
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


# --- The links of a text ---------------------------------------------------------------------


def items(reply: dict) -> list[dict]:
    return [item for group in reply["groups"] for item in group["items"]]


def ledger(side) -> review_state.ReviewStateStore:
    return review_state.ReviewStateStore(side.root)


def test_the_links_of_a_text_are_shown_with_what_says_so(side):
    links = "[[Shelf/Zinc]]"
    pages = {
        "Shelf/Zinc.md": page("Zinc", "text\n"), "Shelf/Ash.md": page("", "text\n"), "Shelf/caf\u00e9 bench.md": page("Bench", "text\n"),
        "Shelf/Empty.md": "", "Shelf/Header only.md": "---\ntype: insight\n---",
        "Shelf/Prose.md": page("Prose", f"\u00e9\U0001f528 \u2028 See {links} and [[Shelf/Ash|the ash]].\n\n> again {links}\n\n[[Shelf/Nothing here]]\n"),
        "Shelf/Fence.md": page("Fence", f"`{links}`\n\n```\n{links}\n```\n"),
        "Shelf/No line end.md": f"---\ntype: insight\n---\n\n{links}",
        "Shelf/Windows.md": page("Windows", f"a\n{links}\n").replace("\n", "\r\n"),
        "Shelf/Names.md": page("Names", "[[shelf/ZINC]] [[Zinc]] [[Shelf/CAFE\u0301 bench]] [[Shelf/cafe\u0301 bench]] [[Shelf/Zinc#Part]] [[Names]]\n"),
        "Shelf/Untitled.md": f"---\ntype: insight\ntitle: ''\n---\n\n{links}\n",
        "Shelf/Zeta.md": page('Ze"ta \\ \u00e9', f"{links} [[Shelf/Ash]]\n"),
    }

    async def scenario():
        async with serving():
            await side.write(pages)
            for limit in (None, 0, 1, 2, 50, 51, 7):
                reply = await side.same({**QUEUE, "limit": limit})
            full = await side.same(QUEUE)
            assert side.recorded >= {side.path(f"Shelf/{name}.md") for name in ("Zinc", "Ash", "Prose")}
            return reply, full

    _reply, full = asyncio.run(scenario())
    by_path = {Path(group["path"]).stem: group["items"] for group in full["groups"]}
    assert {"Prose", "No line end", "Windows", "Names", "Untitled", "Zeta"} == set(by_path), by_path
    assert all(item["relation_type"] is None and item["options"] and item["internal_evidence"] for item in items(full))
    assert list(items(full)[0])[-3:] == ["internal_evidence", "source_content_hash", "id"]
    assert side.told["served"] == 8


def test_a_line_of_the_page_itself_takes_a_link_out(side):
    listed = lambda *lines: "\n\n## Relations\n\n" + "".join(f"- {line}\n" for line in lines)  # noqa: E731
    pages = {
        "Shelf/Zinc.md": page("Zinc", "text\n"), "Shelf/Ash.md": page("Ash", "text\n" + listed("supports [[Shelf/Back]]", "relates_to [[Shelf/Loose]]")),
        "Shelf/Written.md": page("Written", "[[Shelf/Zinc]] [[Shelf/Ash]]" + listed("links_to [[Shelf/Zinc]]")),
        "Shelf/Meant.md": page("Meant", "[[Shelf/Zinc]] [[Shelf/Ash]]" + listed("supports [[Shelf/Zinc]]")),
        "Shelf/Generic.md": page("Generic", "[[Shelf/Zinc]]" + listed("relates_to [[Shelf/Zinc]]")),
        "Shelf/Unknown.md": page("Unknown", "[[Shelf/Zinc]]" + listed("zigzags_to [[Shelf/Zinc]]")),
        "Shelf/Back.md": page("Back", "[[Shelf/Ash]]\n"), "Shelf/Loose.md": page("Loose", "[[Shelf/Ash]]\n"),
    }

    async def scenario():
        async with serving():
            await side.write(pages)
            for limit in (1, 2, 3):
                await side.same({**QUEUE, "limit": limit})
            return await side.same(QUEUE)

    reply = asyncio.run(scenario())
    assert reply["filtered"]["authored_edge"] >= 3 and items(reply), reply["filtered"]
    assert not {"Back"} & {Path(item["from"]).stem for item in items(reply)}
    assert side.told["served"] == 4


def test_each_decision_takes_an_item_out_until_its_evidence_changes(side):
    names = [f"Shelf/Slip {at}.md" for at in range(6)]

    def written(body: str) -> dict[str, str]:
        return {name: page(Path(name).stem, body) for name in names} | {"Shelf/Zinc.md": page("Zinc", "text\n")}

    async def scenario():
        async with serving():
            await side.write(written("See [[Shelf/Zinc]].\n"))
            open_items = items(await side.same(QUEUE))
            assert len(open_items) == 6
            today = dt.date.today()
            for item, decision in zip(open_items, (
                {"action": "dismiss", "why": "known"},
                {"action": "snooze", "until": (today - dt.timedelta(days=1)).isoformat()},
                {"action": "snooze", "until": today.isoformat()},
                {"action": "snooze", "until": (today + dt.timedelta(days=1)).isoformat()},
                {"action": "competing"},
            ), strict=False):
                ledger(side).apply(item["review_id"], item["fingerprint"], **decision)
            decided = await side.same(QUEUE)
            assert decided["filtered"]["decided"] == 4 and len(items(decided)) == 2
            await side.same({**QUEUE, "limit": 1})
            # A decision holds for the evidence that it was made on.
            await side.write(written("Look at [[Shelf/Zinc]].\n"))
            again = await side.same(QUEUE)
            assert again["filtered"]["decided"] == 0 and len(items(again)) == 6

    asyncio.run(scenario())
    assert side.told["served"] == 4


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_each_bound_on_links_is_told_at_its_last_row_and_one_past(side):
    """Ten items of a page and forty rows of a maker. Lines of the page itself hide the first links, so that a page
    without an item can still say that more is there."""
    targets = [f"Shelf/Part {at:02}" for at in range(41)]

    def linking(count: int, hidden: int = 0) -> str:
        lines = "".join(f"- links_to [[{target}]]\n" for target in targets[:hidden])
        return page("Many", "".join(f"See [[{target}]].\n" for target in targets[:count]) + f"\n## Relations\n\n{lines}")

    async def scenario():
        async with serving():
            await side.write({f"{target}.md": page(target, "text\n") for target in targets})
            told = {}
            for count, hidden in ((10, 0), (11, 0), (40, 40), (41, 40), (41, 0)):
                await side.write({"Shelf/Many.md": linking(count, hidden)})
                reply = await side.same(QUEUE)
                told[count, hidden] = (len(items(reply)), reply["items_truncated"])
            return told

    told = asyncio.run(scenario())
    assert told == {(10, 0): (10, False), (11, 0): (10, True), (40, 40): (0, False), (41, 40): (0, True), (41, 0): (10, True)}
    assert side.told["served"] == 5


@pytest.mark.parametrize("side", ["root"], indirect=True)
def test_the_pages_that_are_looked_at_are_the_most_urgent_ones(side):
    """Four pages are looked at for each page of the reply. The scan stops at the page that fills the last group."""
    listed = "\n\n## Relations\n\n- zigzags_to [[Shelf/Zinc]]\n"
    pages = {
        "Shelf/Zinc.md": page("Zinc", "text\n"), "Shelf/Ash.md": page("Ash", "text\n"),
        **{f"Shelf/Quiet {at}.md": page("Quiet", "text" + listed) for at in range(4)},
        "Shelf/a linked.md": page("Linked", "[[Shelf/Zinc]]\n"), "Shelf/B linked.md": page("Linked", "[[Shelf/Zinc]]\n"),
        "Shelf/\u00e9 linked.md": page("Linked", "[[Shelf/Zinc]]\n"), "Shelf/\U0001f528.md": page("Linked", "[[Shelf/Zinc]]\n"),
        "Shelf/\uffee.md": page("Linked", "[[Shelf/Zinc]]\n"), "Shelf/Claims.md": page("Claims", "[[Shelf/Zinc]]\n\n### Claim\n\nOak lasts.\n"),
    }

    async def scenario():
        async with serving():
            await side.write(pages)
            return [await side.same({**QUEUE, "limit": limit}) for limit in (1, 2, 3, 4, 5, 50)]

    replies = asyncio.run(scenario())
    assert side.told["served"] == 6 and [Path(group["path"]).name for group in replies[1]["groups"]] == ["Claims.md", "B linked.md"], replies[1]
    assert replies[0]["pages_shown"] == 0 and replies[0]["pages_scanned"] == 4 and replies[0]["pages_truncated"]


@pytest.mark.parametrize("place", ["source", "target"])
def test_a_page_with_an_identity_stays_with_python(side, place):
    """Python answers `warming`, since a store lends no snapshot of the identities; the engine answers no queue for it."""
    name = {"source": "Shelf/Slip.md", "target": "Shelf/Zinc.md"}[place]
    pages = {"Shelf/Slip.md": page("Slip", "[[Shelf/Zinc]]\n"), "Shelf/Zinc.md": page("Zinc", "text\n", status="draft")}

    async def scenario():
        async with serving():
            await side.write(pages)
            assert items(await side.same(QUEUE))
            await side.write({name: pages[name].replace("---\n", f"---\nexomem_id: {IDS[1]}\n", 1)})
            assert json.loads(side.python(QUEUE))["status"] == "warming"
            await side.refused(QUEUE, "name_unresolved")
            await side.same(COUNTED)

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_a_replaced_source_is_no_target(side):
    async def scenario():
        async with serving():
            await side.write({"Shelf/Slip.md": page("Slip", "[[Sources/Notes/Raw]] [[Shelf/Zinc]]\n"), "Shelf/Zinc.md": page("Zinc", "text\n"),
                              "Sources/Notes/Raw.md": page("Raw", "text\n", type="source", source_type="article")})
            assert len(items(await side.same(QUEUE))) == 2
            await side.write({"Sources/Notes/Raw.md": page("Raw", "text\n", type="source", source_type="article", exomem_id=IDS[2])})
            await side.refused(QUEUE, "name_unresolved")
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{IDS[2]}.json").write_text("{}")
            assert len(items(await side.same(QUEUE))) == 1

    asyncio.run(scenario())
    assert side.told["served"] == 2


# --- What the units of the pages say ---------------------------------------------------------


def claim(name: str, *relations: str, kind: str = "Claim", text: str = "Oak lasts.") -> str:
    said = f"- relations: {', '.join(relations)}\n" if relations else ""
    return f"## {kind}\n- id: {name}\n{said}\n{text}\n\n"


def asking(name: str, text: str = "Which oak lasts?") -> str:
    return claim(name, kind="Open Question", text=text)


def of(reply: dict, method: str) -> list[dict]:
    return [item for item in items(reply) if item["method"] == method]


def test_what_a_unit_says_is_offered_to_its_page(side):
    zinc, ash = "[[Shelf/Zinc]]", "[[Shelf/Ash]]"
    pages = {
        "Shelf/Zinc.md": page("Zinc", claim("grey")), "Shelf/Ash.md": page("Ash", "text\n"),
        "Shelf/Says.md": page("Says", claim("oak", f"supports: {zinc}", f"Contradicts: {ash}") + claim("elm", f"supports: {zinc}")),
        "Shelf/Many units.md": page("Many", "".join(claim(f"part-{at}", f"supports: {zinc}") for at in range(7))),
        "Shelf/No name.md": page("No name", f"## Claim\n- relations: supports: {ash}\n\nElm bends.\n"),
        "Shelf/Said.md": page("Said", claim("oak", f"supports: {zinc}", f"answers: {ash}") + f"## Relations\n\n- supports {zinc}\n"),
        "Shelf/Itself.md": page("Itself", claim("oak", "supports: [[Shelf/Itself]]")),
        "Shelf/Absent.md": page("Absent", claim("oak", "supports: [[Shelf/Nothing here]]")),
        "Shelf/Plain.md": page("Plain", claim("oak", f"relates_to: {zinc}", f"links_to: {ash}")),
        "Shelf/Unknown.md": page("Unknown", claim("oak", f"zigzags to: {zinc}")),
    }

    async def scenario():
        async with serving():
            await side.write(pages)
            for limit in (1, 3):
                await side.same({**QUEUE, "limit": limit})
            return await side.same(QUEUE)

    reply = asyncio.run(scenario())
    lifted = {(Path(item["from"]).stem, Path(item["to"]).stem) for item in of(reply, "unit_relation_lift")}
    assert lifted >= {("Says", "Zinc"), ("Says", "Ash"), ("Many units", "Zinc"), ("No name", "Ash"), ("Said", "Ash")} and ("Said", "Zinc") not in lifted, lifted
    assert not {"Itself", "Absent", "Unknown"} & {name for name, _to in lifted} and reply["filtered"]["placeholder_target"] == 1
    assert all(item["bullet"] for item in of(reply, "unit_relation_lift"))
    assert side.told["served"] == 3


def test_questions_and_targets_that_pages_share_join_them(side):
    zinc = "[[Shelf/Zinc]]"
    pages = {
        "Shelf/Zinc.md": page("Zinc", "text\n"),
        "Shelf/Asks.md": page("Asks", asking("one") + asking("two", "What holds a lamp?") + asking("three")),
        "Shelf/Also asks.md": page("Also", asking("same", "  WHICH oak lasts  ") + asking("again", "Which oak lasts??")),
        "Shelf/Nearly asks.md": page("Nearly", asking("near", "Which oak lasted?")),
        "Shelf/Observes.md": page("Observes", "## Observations\n- [question] What holds a lamp?\n"),
        "Shelf/Known.md": page("Known", asking("one") + "## Relations\n\n- relates_to [[Shelf/Asks]]\n- links_to [[Shelf/Also asks]]\n"),
        "Shelf/Joined.md": page("Joined", asking("one") + "## Relations\n\n- supports [[Shelf/Asks]]\n"),
        "Shelf/Answers.md": page("Answers", claim("a", f"answers: {zinc}") + claim("b", f"resolves: {zinc}")),
        "Shelf/Rival.md": page("Rival", claim("r", f"answers: {zinc}")),
        "Shelf/Beside.md": page("Beside", claim("s", f"supports: {zinc}")),
        "Shelf/Elsewhere.md": page("Elsewhere", claim("e", "answers: [[Shelf/Beside]]")),
        "Shelf/Void.md": page("Void", claim("v", "answers: [[Shelf/Nothing here]]")),
        "Shelf/Void too.md": page("Void too", claim("w", "answers: [[Shelf/Nothing here]]")),
    }

    async def scenario():
        async with serving():
            await side.write(pages)
            for limit in (1, 2, 4):
                await side.same({**QUEUE, "limit": limit})
            return await side.same(QUEUE)

    reply = asyncio.run(scenario())
    asked = {(Path(item["from"]).stem, Path(item["to"]).stem) for item in of(reply, "shared_open_question")}
    assert ("Asks", "Also asks") in asked and ("Observes", "Asks") in asked and ("Known", "Asks") not in asked and ("Joined", "Asks") not in asked, asked
    assert "Nearly asks" not in {name for pair in asked for name in pair}
    settled = {(Path(item["from"]).stem, Path(item["to"]).stem) for item in of(reply, "shared_resolution_target")}
    assert settled == {("Answers", "Rival"), ("Rival", "Answers"), ("Void", "Void too"), ("Void too", "Void")}, settled
    assert side.told["served"] == 4


@pytest.mark.parametrize("side", ["root"], indirect=True)
def test_each_maker_offers_three_pages_and_tells_of_a_fourth(side):
    """The count that each maker keeps for a page, at its last candidate and one past."""
    def shelf(method: str, count: int) -> dict[str, str]:
        names = [f"Shelf/Part {at}" for at in range(count)]
        body = {
            "lift": "".join(claim(f"a{at}", f"supports: [[{name}]]") for at, name in enumerate(names)),
            "question": asking("one"), "target": claim("one", "answers: [[Shelf/Zinc]]"),
        }[method]
        other = {"lift": "text\n", "question": asking("two"), "target": claim("two", "resolves: [[Shelf/Zinc]]")}[method]
        rest = {f"Shelf/Part {at}.md": page("Part", other if at < count else "text\n") for at in range(4)}
        return rest | {"Shelf/Zinc.md": page("Zinc", "text\n"), "Shelf/All.md": page("All", body)}

    async def scenario():
        async with serving():
            told = {}
            for method, maker in (("lift", "unit_relation_lift"), ("question", "shared_open_question"), ("target", "shared_resolution_target")):
                for count in (3, 4):
                    await side.write(shelf(method, count))
                    reply = await side.same(QUEUE)
                    told[method, count] = (len([item for item in of(reply, maker) if item["from"] == "Shelf/All.md"]), reply["items_truncated"])
            return told

    told = asyncio.run(scenario())
    assert told == {(method, count): (3, count == 4) for method in ("lift", "question", "target") for count in (3, 4)}, told
    assert side.told["served"] == 6


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_the_rows_of_a_unit_maker_are_told_at_the_last_and_one_past(side):
    """Two hundred rows of one maker for a page, for lifted relations, shared questions and shared targets."""
    zinc = "[[Shelf/Zinc]]"

    async def scenario():
        async with serving():
            await side.write({"Shelf/Zinc.md": page("Zinc", "text\n")})
            told = {}
            for method, one, two in (
                ("lift", lambda at: claim(f"a{at}", f"supports: {zinc}"), None),
                ("question", lambda at: asking(f"a{at}"), asking("b")),
                ("target", lambda at: claim(f"a{at}", f"answers: {zinc}"), claim("b", f"answers: {zinc}")),
            ):
                for count in (200, 201):
                    await side.write({"Shelf/Many.md": page("Many", "".join(one(at) for at in range(count))), "Shelf/Other.md": page("Other", two or "text\n")})
                    told[method, count] = (await side.same(QUEUE))["items_truncated"]
            return told

    told = asyncio.run(scenario())
    assert told == {(method, count): count == 201 for method in ("lift", "question", "target") for count in (200, 201)}, told
    assert side.told["served"] == 6


def test_a_relation_to_a_part_of_a_page_stays_with_python_only_where_two_meet(side):
    pages = {
        "Shelf/Zinc.md": page("Zinc", claim("grey")), "Shelf/One.md": page("One", claim("a", "answers: [[Shelf/Zinc#grey]]")),
        "Shelf/Two.md": page("Two", "text\n"),
    }

    async def scenario():
        async with serving():
            await side.write(pages)
            assert of(await side.same(QUEUE), "unit_relation_lift")
            await side.write({"Shelf/Two.md": page("Two", claim("b", "answers: [[Shelf/Zinc]]"))})
            await side.refused(QUEUE, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == 1


def test_a_page_whose_definitions_are_missing_shares_nothing_that_the_engine_would_tell(side):
    pages = {"Shelf/Zinc.md": page("Zinc", "text\n"), "Shelf/One.md": page("One", asking("a")), "Shelf/Two.md": without("registry_scope: quay", asking("b"))}

    async def scenario():
        async with serving():
            await side.write(pages)
            await side.refused(QUEUE, "page_unported")
            await side.write({"Shelf/Two.md": without("registry_scope: quay", "text\n")})
            reply = await side.same(QUEUE)
            assert reply["coverage"]["definitions_unavailable_pages"] == 1 and not reply["coverage"]["relation_scan_complete"]

    asyncio.run(scenario())
    assert side.told["served"] == 1


# --- The Sources that headers name -----------------------------------------------------------


def raw_source(title: str) -> str:
    return page(title, "text\n", type="source", source_type="article")


def test_the_sources_of_a_header_and_the_pages_that_share_them(side):
    told = lambda *lines: "text\n\n## Relations\n\n" + "".join(f"- {line}\n" for line in lines)  # noqa: E731
    pages = {
        "Sources/Notes/Raw.md": raw_source("Raw"), "Sources/Notes/Other.md": raw_source("Other"),
        "Shelf/Zinc.md": page("Zinc", "text\n", sources=["[[Sources/Notes/Raw]]"]),
        "Shelf/Both.md": page("Both", "text\n", sources=["[[Sources/Notes/Other]]", "Sources/Notes/Raw", "[[Sources/Notes/Other|again]]"]),
        "Shelf/Absent.md": page("Absent", "text\n", sources=["[[Sources/Notes/Nothing here]]", "Sources/Nothing.md"]),
        "Shelf/Absent too.md": page("Absent too", "text\n", sources=["[[Sources/Notes/Nothing here]]"]),
        "Shelf/Stated.md": page("Stated", told("derived_from [[Sources/Notes/Raw]]"), sources=["[[Sources/Notes/Raw]]", "[[Sources/Notes/Other]]"]),
        "Shelf/Related.md": page("Related", told("relates_to [[Shelf/Zinc]]", "supports [[Shelf/Both]]"), sources=["[[Sources/Notes/Raw]]"]),
        "Shelf/Plain.md": page("Plain", told("links_to [[Shelf/Zinc]]"), sources=["[[Sources/Notes/Raw]]"]),
        "Shelf/Text.md": page("Text", "text\n", sources="not a link"), "Shelf/Nothing.md": page("Nothing", "text\n", sources=[]),
        "Shelf/Field.md": page("Field", "text\n", related=["[[Sources/Notes/Raw]]"]),
    }

    async def scenario():
        async with serving():
            await side.write(pages)
            for limit in (1, 2, 5):
                await side.same({**QUEUE, "limit": limit})
            return await side.same(QUEUE)

    reply = asyncio.run(scenario())
    named = {(Path(item["from"]).stem, Path(item["to"]).stem) for item in of(reply, "frontmatter_sources")}
    assert named >= {("Zinc", "Raw"), ("Both", "Other"), ("Both", "Raw"), ("Stated", "Other")}, named
    assert reply["filtered"]["placeholder_target"] >= 2 and "Field" not in {name for name, _to in named}
    shared = {(Path(item["from"]).stem, Path(item["to"]).stem) for item in of(reply, "shared_sources")}
    assert ("Zinc", "Both") in shared and ("Related", "Zinc") not in shared and ("Related", "Both") not in shared, shared
    assert ("Absent", "Absent too") in shared, shared
    assert side.told["served"] == 4


@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_each_bound_on_sources_is_told_at_its_last_row_and_one_past(side):
    """Sources that no page stands for, and pages that the page itself relates, leave no item: only a bound tells of more."""
    async def scenario():
        async with serving():
            told = {}
            for count in (40, 41):
                await side.write({"Shelf/Many.md": page("Many", "text\n", sources=[f"[[Sources/Notes/Absent {at:02}]]" for at in range(count)])})
                reply = await side.same(QUEUE)
                told["header", count] = (reply["filtered"]["placeholder_target"], len(items(reply)), reply["items_truncated"])
            await side.write({"Sources/Notes/Raw.md": raw_source("Raw")})
            raw = {"sources": ["[[Sources/Notes/Raw]]"]}
            for count in (40, 41):
                names = [f"Shelf/Slip {at:02}" for at in range(count)]
                lines = "".join(f"- supports [[{name}]]\n" for name in names)
                known = "## Relations\n\n- derived_from [[Sources/Notes/Raw]]\n"
                await side.write({"Shelf/Many.md": page("Many", known + lines, **raw), **{f"{name}.md": page(name, "text\n", status="draft", **raw) for name in names}})
                reply = await side.same(QUEUE)
                told["shared", count] = (reply["filtered"]["authored_edge"], len(items(reply)), reply["items_truncated"])
            return told

    told = asyncio.run(scenario())
    assert told == {(maker, count): (40, 0, count == 41) for maker in ("header", "shared") for count in (40, 41)}, told
    assert side.told["served"] == 4


def test_a_replaced_source_joins_no_pages(side):
    pages = {"Sources/Notes/Raw.md": page("Raw", "text\n", type="source", source_type="article", exomem_id=IDS[3]),
             "Shelf/One.md": page("One", "text\n", sources=["[[Sources/Notes/Raw]]"]), "Shelf/Two.md": page("Two", "text\n", sources=["[[Sources/Notes/Raw]]"])}

    async def scenario():
        async with serving():
            await side.write(pages)
            await side.refused(QUEUE, "name_unresolved")
            receipts = source_corrections.receipt_root(side.root)
            receipts.mkdir(parents=True, exist_ok=True)
            (receipts / f"{IDS[3]}.json").write_text("{}")
            assert not items(await side.same(QUEUE))

    asyncio.run(scenario())
    assert side.told["served"] == 1


# --- The whole reply -------------------------------------------------------------------------


def test_the_relations_of_the_vault_are_read_as_the_vault_means_them(side):
    ash, raw = "[[Shelf/Ash]]", "[[Sources/Notes/Raw]]"

    def registry(**more) -> str:
        """The spellings of a vault: another name for one that a shipped relation extends, and one between some pages alone."""
        return yaml.safe_dump({"schema_version": 1, "extensions": {
            **yaml.safe_load(REGISTRY)["extensions"], "shop.props": relation("Holds it up", parent="supports", aliases=["shores_up"]),
            "shop.wedges": relation("Holds it fast", parent="supports", aliases=["pins"], endpoints={"subject": ["role:compiled"], "object": ["entity:concept"]}),
            **more}}, sort_keys=False)

    pages = {
        "_Schema/relation-registry.yaml": registry(),
        "Sources/Notes/Raw.md": raw_source("Raw"), "Shelf/Ash.md": page("Ash", "text\n"),
        "Shelf/Cut.md": page("Cut", claim("a", f"shores_up: {ash}", f"shop.props: {ash}")),
        "Shelf/Sawn.md": page("Sawn", f"## Relations\n\n- sawn_from {raw}\n- shop.cut_from {ash}\n\n{ash}\n", sources=[raw]),
        "Shelf/Named.md": page("Named", "text\n", sources=[raw]),
    }

    async def scenario():
        async with serving():
            await side.write(pages)
            reply = await side.same(QUEUE)
            assert {item["relation_type"] for item in of(reply, "unit_relation_lift")} == {"shores_up", "shop.props"}, reply
            assert "Sawn" not in {Path(item["from"]).stem for item in of(reply, "frontmatter_sources")}
            # A relation that holds only between some pages needs a check that the engine does not have.
            await side.write({"Shelf/Cut.md": page("Cut", claim("a", f"repairs: {ash}", f"pins: {ash}"))})
            await side.same(QUEUE)
            await side.write({"Shelf/Cut.md": page("Cut", claim("a", f"stays: {ash}")),
                              "_Schema/relation-registry.yaml": registry(**{"shop.braces": relation("Holds a corner", parent="supports", aliases=["stays"], scope={"page_types": ["insight"]})})})
            await side.refused(QUEUE, "page_unported")

    asyncio.run(scenario())
    assert side.told["served"] == 2


def test_files_beside_the_store_and_a_second_name(side, tmp_path):
    pages = {"Shelf/Slip.md": page("Slip", "[[Shelf/Zinc]] [[Far/Lamp]]\n"), "Shelf/Zinc.md": page("Zinc", "text\n"), "Far/Lamp.md": page("Lamp", "text\n")}

    async def scenario():
        async with serving():
            await side.write(pages)
            assert len(items(await side.same(QUEUE))) == 2
            zinc, far = side.root / side.path("Shelf/Zinc.md"), side.root / side.path("Far")
            os.link(zinc, tmp_path / "second name")
            await side.refused(QUEUE, "vault_layout")
            await side.same(COUNTED)
            (tmp_path / "second name").unlink()
            await side.same(QUEUE)
            far.rename(tmp_path / "Far")
            far.symlink_to(tmp_path / "Far", target_is_directory=True)
            await side.refused(QUEUE, "vault_layout")

    asyncio.run(scenario())
    assert side.told["served"] == 3


def test_a_menu_that_no_item_shows_sends_nothing_back(side):
    """The eleventh item of a page takes no menu. Its target has a second name on the disk, which a menu would meet."""
    async def scenario():
        async with serving():
            names = [f"Shelf/Part {at:02}" for at in range(11)]
            await side.write({**{f"{name}.md": page(name, "text\n") for name in names}, "Shelf/Many.md": page("Many", " ".join(f"[[{name}]]" for name in names))})
            await side.same(QUEUE)
            os.link(side.root / side.path("Shelf/Part 10.md"), side.root.parent / "second name")
            reply = await side.same(QUEUE)
            assert reply["items_truncated"] and len(items(reply)) == 10

    asyncio.run(scenario())
    assert side.told["served"] == 2


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.parametrize("side", ["nested"], indirect=True)
def test_generated_vaults_have_the_same_queue(side, seed):
    chance = random.Random(seed)
    names = ["Zinc", "ash", "Oak bench", "\u00e9lan", "Lamp", "Quay", "\U0001f528", "Bell", "moss", "Peat"]
    link = lambda: chance.choice((f"[[Shelf/{chance.choice(names)}]]", f"[[{chance.choice(names)}|it]]", "[[Sources/Notes/Raw]]", "[[Nothing here]]"))  # noqa: E731
    verbs = ("supports", "relates_to", "links_to", *("answers", "resolves") * 4, "derived_from", "cites", "zigzags_to", "contradicts", "sawn_from")

    def body() -> str:
        parts = []
        for at in range(chance.randrange(1, 7)):
            parts.append(chance.choice((
                lambda: f"See {link()} and {link()} \u00e9 \"q\".\n\n",
                lambda at=at: claim(f"a{at}", *(f"{chance.choice(verbs)}: {link()}" for _ in range(chance.randrange(1, 4)))),
                lambda at=at: asking(f"q{at}", chance.choice(("Which oak lasts?", "What holds a lamp?", "\u00c9lan?"))),
                lambda: f"```\n{link()}\n```\n\n",
                lambda: "## Relations\n\n" + "".join(f"- {chance.choice(verbs)} {link()}\n" for _ in range(chance.randrange(1, 4))) + "\n",
                lambda: "## Observations\n- [question] Which oak lasts?\n- [finding] A bell rings\n\n",
            ))())
        return "".join(parts)

    def drawn() -> dict[str, str]:
        front = lambda: {"sources": [link() for _ in range(chance.randrange(3))]} if chance.random() < 0.5 else {}  # noqa: E731
        return {f"Shelf/{name}.md": page(chance.choice((name, "")), body(), **front(), status=chance.choice(("active", "active", "draft"))) for name in names}

    async def scenario():
        async with serving():
            await side.write({"_Schema/relation-registry.yaml": REGISTRY, "Sources/Notes/Raw.md": raw_source("Raw")})
            shown, methods = 0, set()
            for _ in range(6):
                await side.write(drawn())
                for limit in (3, 50):
                    reply = await side.same({**QUEUE, "limit": limit}, refusals=("page_unported",))
                    if reply:
                        shown += reply["shown"]
                        methods |= {item["method"] for item in items(reply)}
                        for item in items(reply)[::5]:
                            ledger(side).apply(item["review_id"], item["fingerprint"], action="dismiss")
            return shown, methods

    shown, methods = asyncio.run(scenario())
    assert shown > 30 and len(methods) == 6 and side.told["served"] >= 6, (shown, methods, side.told)


def test_the_drawn_requests_are_the_same_for_a_seed_and_are_answered(side):
    store = side.root / "store"
    drawn = list(drawn_relation_queue.draw(random.Random(3), side.root, store))
    assert drawn == list(drawn_relation_queue.draw(random.Random(3), side.root, store)) != list(drawn_relation_queue.draw(random.Random(4), side.root, store))
    assert sorted(args["limit"] for args in drawn) == list(range(61)) and all(set(args) == {"mode", "limit"} for args in drawn)
    pages = {"Shelf/Slip.md": page("Slip", "[[Shelf/Zinc]]\n"), "Shelf/Zinc.md": page("Zinc", "[[Shelf/Slip]]\n")}

    async def scenario():
        async with serving():
            await side.write(pages)
            before = ledger(side).path.exists()
            for args in drawn:
                assert side.python(args) == side.python(args)
                await side.same(args)
            assert ledger(side).path.exists() == before, "nobody writes"
            await side.write({"Shelf/Zinc.md": page("Zinc", "[[Shelf/Slip]]\n", exomem_id=IDS[5])})
            for args in drawn[:12]:
                await side.same(args, refusals=("name_unresolved",))

    asyncio.run(scenario())
    assert side.told["served"] >= 61 and side.told["name_unresolved"] >= 11
