"""Page through ranked searches with Python and with the built read engine, and compare each page.

Python is the oracle: a page must have the same bytes from both, its `more` value included, and leave the same row in the
log. A request that the engine does not continue must be refused, because Python words each such error.

Run it as ``test_search_parity.py``: ``PYTHONPATH=tests pytest -p conftest native/test_search_paging_parity.py``.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import json
import sqlite3
import sys
from contextlib import closing
from difflib import unified_diff
from pathlib import Path
from types import SimpleNamespace

import pytest

REPOSITORY = Path(__file__).resolve().parents[1]
for entry in (REPOSITORY, REPOSITORY / "native"):
    sys.path.insert(0, str(entry))

from test_read_page_parity import (  # noqa: E402
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    save,
    vault_root,  # noqa: F401
)
from test_search_parity import (  # noqa: E402
    BENCHMARK,
    engine_search,
    filed,
    logged_searches,
    python_search,
    same_search,
    serving,
    settled,
)

from benchmarks.read_conformance import cases, fixtures  # noqa: E402
from evermatter import (  # noqa: E402
    access,
    find,
    kbdir,
    ranked_paging,
    read_engine_client,
    read_engine_search_state,
    semantic_contract,
    unit_listing,
)
from evermatter.collection_store import capability, connection  # noqa: E402
from evermatter.governance import policy  # noqa: E402
from evermatter.vault_store import read as store_read  # noqa: E402
from evermatter.vault_store import rederive  # noqa: E402

pytestmark = pytest.mark.timeout(400)

TOKEN = "Python words the error of a value that it did not return for this search"
UNITS = "a search of units is not ported"
#: The cases of the paged fixture that the engine leaves to Python, each with why.
REFUSED = {
    "search-ranked-continuation-not-minted": TOKEN,
    "search-continuation-of-another-search": TOKEN,
    "search-continuation-this-search-cannot-continue": TOKEN,
    "search-ranked-pool-end": UNITS,
    "search-ranked-first-page-at-pool-depth": UNITS,
    "search-ranked-continued-empty-pool-end": UNITS,
    "search-unit-list-continuation-not-minted": TOKEN,
    "search-unit-list-empty": "a filter of the pages is not ported for a list of units",
    **dict.fromkeys((
        "search-near-categories-tie-first", "search-near-categories-not-counted", "search-list-categories-not-countable",
        "search-list-categories-none-in-use",
    ), "a count under a filter, with words or of pages is not ported"),
    **dict.fromkeys((
        "search-list-categories-invalid-category", "search-list-categories-with-query", "search-list-categories-with-more",
        "search-list-categories-no-category-name", "search-list-categories-too-many",
    ), "Python words the error of a list of categories"),
    **dict.fromkeys((
        "search-widened-tiers", "search-widen-with-list-categories", "search-widened-first-page-cut",
        "search-widened-related-page", "search-widened-ranked-by-text", "search-widened-page-search",
        "search-widened-keyword-no-match", "search-widened-keyword-query", "search-widen-without-categories",
        "search-widen-passage", "search-widened-relation-check", "search-widened-dimension-check",
        "search-widened-no-complete-list"), "a search widened by category ties is not ported"),
}

FOLDER = "Knowledge Base/Notes/Insights"
SCHEMA = "Knowledge Base/_Schema"
#: A vocabulary with a category and a kind of its own, and one of each that holds on the pages of one project only.
OVERLAY = """schema_version: 1
categories:
  harbour_rule: {description: A rule of the harbour, aliases: [quay rule]}
  yard_rule: {description: A rule of one project, scope: {projects: [yard]}}
kinds:
  mooring: {description: Where a boat lies, heading_aliases: [berths]}
  slipway: {description: A kind of one project, scope: {projects: [yard]}}
"""
#: A rule that shows the owner less of one folder.
GOVERNED = {
    "scopes": 'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FAV\nname: Insights\npaths: ["Notes/Insights/**"]\n',
    "rules": 'governance_version: 1\nid: 01ARZ3NDEKTSV4RRFFQ69G5FB0\nscope_ids: ["01ARZ3NDEKTSV4RRFFQ69G5FAV"]\n'
             "audience: owner\nceiling: 1\n",
}
#: Ties of each kind and state, one through an alias of the vault's own category. `gale` is tied and in no page. Each is its
#: kind, its ends and how it is saved after it was proposed.
TIES = {
    "tern": ("kind_of", "tern", "bird", {"attributes": {"review": "accepted"}}),
    "sandwich": ("kind_of", "sandwich_tern", "tern", {"attributes": {"review": "accepted"}}),
    "gale": ("kind_of", "gale", "bird", {"attributes": {"review": "accepted"}}),
    "rule": ("kind_of", "quay_rule", "bird", {"attributes": {"review": "accepted"}}),
    "omen": ("related", "omen", "bird", {"attributes": {"review": "accepted"}}),
    "luck": ("related", "luck", "omen", {"attributes": {"review": "accepted"}}),
    "claim": ("related", "bird", "claim", {}),
    "signal": ("kind_of", "signal", "bird", {"status": "deprecated", "attributes": {"review": "accepted"}}),
}


async def tied_up(client, ties: dict) -> None:
    """Save the ties as an owner does: each proposed first, then as it is to be."""
    proposed = {key: {"attributes": {"tie_kind": kind, "from": narrow, "to": broad, "review": "proposed"}}
                for key, (kind, narrow, broad, _) in ties.items()}
    for entries in (proposed, {key: later for key, (*_, later) in ties.items() if later}):
        held = await call(client, "inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "category-ties"}})
        await call(client, "manage_memory", {"operation": "schema.save", "arguments": {
            "subject": "category-ties", "expected_hash": held["content_hash"], "proposal": {"upsert": entries}, "why": "Invented ties."}})


def counted_pages() -> dict[str, str]:
    """Pages of categories to count: close and far spellings, ties, labels that are no category, and a replaced page."""
    lines = {
        "Birds": [*["- [tern] A tern"] * 2, "- [sandwich tern] A rare tern", *["- [omen, tern] A tern at dusk"] * 3, "- [luck] A feather"],
        "Names": ["- [birds] Close by one letter", "- [bir] Close by one letter", "- [barge] Not close", "- [sea bird] Close by a part", "- [bard] Close by one letter",
                  "- [caf\u00e9] A name with an accent", "- [stra\u00dfe] A name that folds", "- [\u043f\u0440\u0438\u0447\u0430\u043b] A quay",
                  "- [\u6e2f\u53e3] A harbour", "- [level \u00b2] A small number", "- [facts, fact] Two labels", "- [quay-rule] An alias"],
        "Headings": ["## 2025-01-02 what's new?", "", "A dated heading.", "", "## Gull \U0001f600 day", "", "A heading with a sign.", "",
                     "## Finding", "", "A block that goes by its heading.", "", "## Decision", "", "- category: rare bird", "", "A choice.",
                     "", "## \u0420\u0435\u0448\u0435\u043d\u0438\u0435", "", "A heading in another script."],
    }
    head = "---\nexomem_id: 00000000-0000-4000-8000-{:012d}\ntype: insight\nupdated: 2025-02-0{}\n---\n\n# {}\n\n{}\n"
    return {f"{FOLDER}/{name}.md": head.format(200 + at, at, name, "\n".join(text)) for at, (name, text) in enumerate(lines.items(), 1)}


def unit_pages() -> dict[str, str]:
    """Pages whose units differ in what a list reads: their labels, anchors, days, verdicts, links and lengths."""
    def page(title: str, body: str, **front: str) -> str:
        fields = {"type": "insight", "title": title, "updated": "2025-03-04", **front}
        return "".join(["---\n", *(f"{key}: {value}\n" for key, value in fields.items()), "---\n\n", f"# {title}\n\n{body}\n"])

    many = "\n".join(f"- [signal] Lamp {number} was lit" for number in range(23))
    pages = {
        "Tide log": page("Tide log", "\n".join((
            "## Observations", "", "- [fact] The quay closes at six ^closes", "- [Decision] Same words", "- [decision] Same words",
            "- [quay rule, fact] Two kinds, see [[Moon log]] and `[[Moon log]]` #tide (from the log) ^two kinds",
            "- [facts]   Wide   and \u00e9t\u00e9 \u201cquay\u201d ^Stra\u00dfe", f"- [fact] {'A long line of the log. ' * 20}",
            f"- [fact] {'x' * 319} y", f"- [fact] {'x' * 318} yz")), status="active"),
        "Moon log": page("Moon log", "\n".join((
            "## Decision", "", "- id: opens", "- verdict: Confirmed", "- category: fact, quay rule", "", "The north quay opens.",
            "", "- [fact] Inside a block", "", "## Berths", "", "A mooring at the quay.", "", "## Claim", "",
            "- verdict: maybe so", "", "A claim that is a category of its own.", "", "## Decision", "",
            "- category: fact, fact", "", "A list with one category twice.")), status="draft"),
        # A block around the note of where a page came from: Python counts it and shows it in no list.
        "Sent log": page("Sent log", "## Decision\n\nA sent decision.\n\n<!-- exomem-origin:v1 {} -->\n\n## Facts\n\nNo unit."),
        "Old log": page("Old log", "- [fact] An old rule\n- [fact] Another old rule", status="superseded",
                        superseded_by='"[[Tide log]]"'),
        "Undated log": "---\ntype: insight\n---\n\n# Undated log\n\n- [fact] No day at all\n",
        "Signals": page("Signals", many, updated="2025-03-04T10:00:00Z", type="pattern"),
        "index": page("index", "- [fact] A line of a list of pages"),
    }
    pages = {f"{FOLDER}/{name}.md": text for name, text in pages.items()} | {
        "Loose/Outside.md": page("Outside", "- [fact] A fact outside the managed folder"),
    }
    return {path: text.replace("---\n", f"---\nexomem_id: 00000000-0000-4000-8000-{number:012d}\n", 1)
            for number, (path, text) in enumerate(pages.items(), 1)}


@pytest.fixture
def service(vault_root, engine, tmp_path, monkeypatch):  # noqa: F811
    """The vault, a client of the engine over it and the log of the worker's searches."""
    client = read_engine_client.ReadEngineClient(engine[1])
    client.reopen_store(1)
    monkeypatch.setenv("EVERMATTER_LOG_DIR", str(tmp_path / "log"))
    monkeypatch.delenv("EVERMATTER_DISABLE_QUERY_LOG", raising=False)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
    return SimpleNamespace(root=vault_root, engine=client, log=tmp_path / "log" / "queries.jsonl")


async def current(root: Path) -> None:
    """Hold what a running service holds: the corpus for the citations, and the names of the pages for the links."""
    await asyncio.to_thread(semantic_contract.build_corpus_context, root)
    assert await asyncio.to_thread(find.await_query_resolver_build, root, 60) is not None


async def same_page(client, service, args: dict, shape: str | None = None) -> dict:
    """Python's reply to a search that the engine, asked first, answers with the same bytes."""
    served = await asyncio.to_thread(engine_search, service.engine, service.root, args)
    before = len(logged_searches(service.log))
    oracle = await python_search(client, args)
    [row] = logged_searches(service.log)[before:]
    if any(args.get("options", {}).get(axis) for axis in ("categories", "kinds")):
        same_list(oracle, served, row, service.root, shape or json.dumps(args))
    else:
        same_search(oracle, served, row, shape or json.dumps(args))
    assert json.dumps(served.reply) == json.dumps(oracle), shape or args
    return oracle


def same_list(oracle: dict, served: read_engine_client.EngineReply, logged: dict, root: Path, shape: str) -> None:
    """`same_search` for a list of units, whose log row names no page: each unit leaves by a record of its own."""
    assert (served.status, served.reason) == ("served", None), (shape, oracle)
    ours, theirs = (json.dumps(reply, indent=1).splitlines() for reply in (served.reply, oracle))
    difference = "\n".join(unified_diff(theirs, ours, "python", "engine", n=1, lineterm=""))
    assert not difference, f"{shape}\n{difference}"
    with store_read.snapshot(root) as view:
        metas = view.page_metas([hit["parent_path"] for hit in oracle["hits"]])
    assert [(record["path"], record["unit"], record["revision"], json.loads(record["fragment"]), bool(record.get("whole")))
            for record in served.records] == [
        (hit["parent_path"], hit["unit_ref"], metas[hit["parent_path"]].revision, hit, False) for hit in oracle["hits"]], shape
    assert served.intents == [{"kind": "query_log", **logged}], shape


async def same_count(client, service, options: dict, **args) -> dict:
    """Python's list of the categories in use, which the engine, asked first, gives with the same bytes. It shows no page, so
    it has no record. The log names the one unit that the search beside it found, and has no row when nothing was searched."""
    args = {**args, "options": {"list_categories": True, **options}}
    served = await asyncio.to_thread(engine_search, service.engine, service.root, args)
    before = len(logged_searches(service.log))
    oracle = await python_search(client, args)
    assert (served.status, served.reason) == ("served", None), (args, oracle)
    assert json.dumps(served.reply, indent=1) == json.dumps(oracle, indent=1), args
    assert served.records == [], args
    assert served.intents == [{"kind": "query_log", **row} for row in logged_searches(service.log)[before:]], args
    return oracle


async def without_units(client, service) -> None:
    """Make the first write of the service, and leave a vault in which no page has a unit."""
    note = await call(client, "create_note", {
        "title": "Quay watch", "type": "insight", "unlinked_reason": "standalone",
        "content": "Quay watch.\n\n## Observations\n- [fact] A watch was kept"})
    await settled(service.root, [note["path"]])
    await asyncio.to_thread(save, service.root, note["path"], "# Quay watch\n\nNo unit.\n")
    await settled(service.root, [note["path"]])


async def refused(service, args: dict, reason: str = "args_unported", **search) -> None:
    served = await asyncio.to_thread(engine_search, service.engine, service.root, args, **search)
    assert (served.status, served.reason, served.reply) == ("not_served", reason, None), args


async def every_page(client, service, args: dict) -> list[dict]:
    """Each page of the search, from the first to the one that names no other."""
    pages = [await same_page(client, service, args)]
    while more := pages[-1].get("continuation"):
        assert len(pages) < 30, args
        pages.append(await same_page(client, service, {**args, "more": more}))
    return pages


def test_the_paged_cases_have_pythons_bytes(service):
    """Catches a page, a `more` value or a first line that is not Python's, also when the ranking changed meanwhile."""

    async def scenario():
        async with serving() as client:
            async def step(tool: str, args: dict):
                reply = await call(client, tool, args)
                return SimpleNamespace(error=False, reply=reply.get("result", reply))

            replies = await fixtures.build(step, "signals", fixtures.NESTED)
            built = [(args if isinstance(args, dict) else args.arguments, reply)
                     for (tool, args), reply in zip(fixtures.steps("signals", fixtures.NESTED), replies, strict=True)
                     if tool == "search_memory"]
            await settled(service.root, [])
            await current(service.root)

            async def continued(args: dict) -> dict:
                """The arguments with the value that `more` names, as the scoreboard fills it in (`child._continued`)."""
                more = args.get("more")
                if not isinstance(more, dict):
                    return args
                asked = {name: value for name, value in args.items() if name != "more"}
                if more.get("built"):
                    [*_, page] = [reply for sent, reply in built if sent == asked]
                    assert "continuation" in page, (args, page)
                    return {**asked, "more": page["continuation"]}
                first, token = more.get("of", asked), {}
                for _ in range(1, more["page"]):
                    page = await python_search(client, {**first, **token})
                    assert "continuation" in page, (args, page)
                    token = {"more": page["continuation"]}
                return {**asked, **token}

            asked = [case for case in cases.load(BENCHMARK / "public_cases.jsonl")
                     if case.op == "search" and case.fixture == "signals"]
            assert REFUSED.keys() <= {case.id for case in asked}
            pages = {}
            for case in asked:
                args = await continued(case.args)
                if case.id in REFUSED:
                    await refused(service, args)
                elif args.get("options", {}).get("list_categories"):
                    await same_count(client, service, args["options"])
                else:
                    pages[case.id] = await same_page(client, service, args, case.id)
            shown = {name.removeprefix("search-ranked-"): page for name, page in pages.items()}
            assert shown["first-page"]["continuation"] and "offset" not in shown["first-page"]
            assert shown["continued-page"]["offset"] == 2 and shown["changed"]["list_changed"] is True
            assert shown["last-page"]["more_may_match"] is False
            assert shown["continued-empty"]["hits"] == [] and "next_action" not in shown["continued-empty"]
            assert shown["page-without-seen-hits-empty"]["next_action"]["state"] == "search_miss"

    asyncio.run(scenario())


def test_every_page_of_a_search_has_pythons_bytes(service, monkeypatch):
    """Catches a page that drops an argument from its value, that repeats or loses a hit, that shows the picture or the
    evidence of a hit on another page, or that misses the end of the pool."""

    async def scenario():
        async with serving() as client:
            await call(client, "save_evidence", {
                "scope": "quay", "category": "photos", "name": "gull-on-the-quay.jpg",
                "text": "Invented placeholder for a gull photo.", "description": "A gull on the invented quay."})
            watch = await call(client, "create_note", {
                "title": "Gull watch", "type": "insight", "unlinked_reason": "standalone",
                "content": "Gull watch notes.\n\n![[Evidence/quay/photos/gull-on-the-quay.jpg]]\n\n## Observations\n"
                           "- [finding] A gull sat on the quay"})
            pages = {f"{FOLDER}/Gull tally {number}.md": (
                f"---\ntype: {'pattern' if number % 3 else 'insight'}\nupdated: 2025-01-{number:02d}\n---\n\n"
                f"# Gull tally {number}\n\n{'A gull rested. ' * number}\n\nSee [[Gull tally {number % 7 + 1}]].\n")
                for number in range(1, 8)}
            pages[f"{FOLDER}/Marta Vane.md"] = "---\ntype: insight\n---\n\n# Marta Vane\n\nMarta counts each gull.\n"
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            cards = [await filed(service.root, f"gulls-{name}.json", [{"bird": "gull", "seen": name}])
                     for name in ("dawn", "noon")]
            # The note with the picture too: a pass of it that ends during the walks moves it up the ranking.
            await settled(service.root, [watch["path"], *pages, *cards])
            await current(service.root)
            await python_search(client, {"query": "gull"})  # brings the index of dataset values up to date

            walks = {}
            for shape in (
                {"limit": 1}, {"limit": 3}, {"limit": 3, "detail": "full"}, {"limit": 4, "options": {"scope": "vault"}},
                {"limit": 2, "types": ["insight"]}, {"limit": 3, "types": []}, {"limit": 3, "projects": [], "tags": []},
                {"limit": 3, "filters": {}}, {"limit": 3, "options": {}}, {"limit": 3, "options": {"rerank": False}},
                {"limit": 3, "options": {"scope": "kb"}}, {"limit": 3, "file_types": []},
                {"limit": 1, "file_types": ["image"]}, {"limit": 1, "options": {"file_types": ["image"]}},
                {"limit": 3, "options": {"exclude_file_types": ["image"]}}, {"limit": 3, "detail": "compact"},
            ):
                walks[json.dumps(shape)] = await every_page(client, service, {"query": "gull", **shape})
            alone = walks[json.dumps({"limit": 1})]
            # The card of a dataset and the values in it are two hits, of which only the card has an id.
            found = [(hit["title"], "id" in hit) for page in alone for hit in page["hits"]]
            assert len(found) == len(set(found)) > 9, found
            states = [page.get("next_action", {}).get("state") for page in alone]
            assert {"media_view", "more_results"} <= set(states), "a file to look at comes before the next page"
            pictured = [page for page in alone if any("pictures" in hit for hit in page["hits"])]
            assert pictured and all(page["next_action"]["state"] == "media_view" for page in pictured)
            assert any("id" not in hit for page in alone[1:] for hit in page["hits"]), "a dataset is on a later page"
            await every_page(client, service, {"query": "Who is Marta Vane? gull", "limit": 2})
            await every_page(client, service, {"query": "Gull watch \u00e9t\u00e9 \u201cquay\u201d", "limit": 2})

            # A value is good for its own search alone, and only as it was written.
            first = {"query": "gull", "limit": 3}
            more = (await python_search(client, first))["continuation"]
            for args in (
                {**first, "more": more, "limit": 4}, {**first, "more": more, "types": []}, {**first, "more": more.upper()},
                {**first, "more": f"{more}="}, {**first, "more": ""}, {**first, "more": more, "query": "gulls"},
                {**first, "more": more, "options": {"rerank": False}},
            ):
                await refused(service, args)
            await same_page(client, service, {**first, "more": more, "detail": "full"})
            await refused(service, {**first, "more": more}, release_gate=1000)

            # A pool as deep as it can be leaves no value behind it: at page one, and at the last page of it.
            with monkeypatch.context() as shallow:
                shallow.setattr(ranked_paging, "POOL_DEPTH", 5)
                read_engine_search_state._paging.cache_clear()
                try:
                    [whole] = await every_page(client, service, {"query": "gull", "limit": 5})
                    # A page with a file to look at says so before it says to narrow the search.
                    assert "continuation" not in whole and whole["more_may_match"], whole
                    assert whole["next_action"]["state"] in {"narrow_search", "media_view"}, whole
                    *_, last = await every_page(client, service, {"query": "gull tally", "limit": 2})
                    assert last["offset"] and last["more_may_match"] and "continuation" not in last, last
                finally:
                    read_engine_search_state._paging.cache_clear()

            # The ranking moves between two pages, and each later page says so.
            second = await same_page(client, service, {**first, "more": more})
            await asyncio.to_thread(save, service.root, f"{FOLDER}/Gull gull.md", "# Gull gull\n\nGull gull gull gull.\n")
            await settled(service.root, [f"{FOLDER}/Gull gull.md"])
            await asyncio.to_thread(find.await_query_resolver_build, service.root, 60)
            third = await same_page(client, service, {**first, "more": second["continuation"]})
            assert third["list_changed"] and "To start over" in third["next_action"]["say"], third
            fourth = await same_page(client, service, {**first, "more": third["continuation"]})
            assert fourth["list_changed"], fourth
            missing = await python_search(client, {"query": "gull", "limit": 3, "more": more, "types": ["insight"]})
            assert "error" in missing, "control: Python words the error of a value of another search"

    asyncio.run(scenario())


def test_the_deepest_page_is_a_hundred_hits(service):
    """Catches a full page of the largest size that offers another one, and a larger limit that is not a hundred."""

    async def scenario():
        async with serving() as client:
            await call(client, "create_note", {
                "title": "Tern watch", "content": "A tern.\n\n## Observations\n- [finding] A tern", "type": "insight",
                "unlinked_reason": "standalone"})
            pages = {f"{FOLDER}/Tern {number}.md": f"---\ntype: insight\n---\n\n# Tern {number}\n\n{'A tern. ' * (number % 9 + 1)}\n"
                     for number in range(104)}
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(pages))
            await current(service.root)
            for limit in (100, 250):
                whole = await same_page(client, service, {"query": "tern", "limit": limit})
                assert len(whole["hits"]) == 100 and whole["next_action"]["state"] == "narrow_search", whole["user_summary"]
            first, second = await every_page(client, service, {"query": "tern", "limit": 60})
            assert (len(first["hits"]), len(second["hits"])) == (60, 40), second["user_summary"]
            assert second["more_may_match"] and second["next_action"]["state"] == "narrow_search"

    asyncio.run(scenario())


def test_every_page_of_a_list_of_units_has_pythons_bytes(service):
    """Catches a unit that a list loses, repeats or shows with another page's facts, a total that counts another thing than
    Python's, and a list that is served although Python says more of it, or keeps some of it back."""

    async def scenario():
        async with serving() as client:
            await asyncio.to_thread(save, service.root, f"{SCHEMA}/semantic-language-registry.yaml", OVERLAY)
            await call(client, "create_note", {  # the first write of the service, which also makes the index of waiting pages
                "title": "Quay watch", "type": "insight", "unlinked_reason": "standalone",
                "content": "Quay watch.\n\n## Observations\n- [fact] A watch was kept"})
            pages = unit_pages()
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, [path for path in pages if path.startswith("Knowledge Base/")])
            await current(service.root)

            walks = {}
            for shape in (
                {"options": {"categories": ["fact"]}}, {"limit": 1, "options": {"categories": ["fact"]}},
                {"limit": 5, "options": {"categories": ["Signals", "decision"], "scope": "vault"}}, {"limit": 5, "options": {"categories": ["Facts", "fact"]}},
                {"limit": 4, "query": "", "options": {"categories": ["fact", "decision"], "scope": "kb"}},
                {"limit": 4, "query": " \n", "options": {"categories": ["quay rule", "fact"], "rerank": False}},
                {"limit": 7, "options": {"kinds": ["observation"]}}, {"limit": 3, "options": {"kinds": ["Decisions", "claim"]}},
                {"options": {"kinds": ["berths"]}}, {"options": {"kinds": ["gannet"]}}, {"options": {"kinds": ["slipway"]}},
                {"limit": 2, "options": {"categories": ["fact", "decision", "claim"], "kinds": ["decision", "mooring", "claim"]}},
                {"limit": 9, "options": {"categories": ["signal"]}}, {"limit": 22, "options": {"categories": ["signal"]}},
                {"limit": 23, "detail": "compact", "filters": {}, "options": {"categories": ["signal"]}},
                {"limit": 250, "options": {"categories": ["signal", "fact"], "kinds": None}},
            ):
                walks[json.dumps(shape)] = await every_page(client, service, shape)
            everything = [hit for page in walks[json.dumps({"limit": 1, "options": {"categories": ["fact"]}})] for hit in page["hits"]]
            assert len({hit["unit_ref"] for hit in everything}) == len(everything) > 9, everything
            assert {hit["parent_title"] for hit in everything} >= {"Tide log", "Moon log", "Old log", "Undated log"}
            assert any(hit.get("verdict") == "confirmed" for hit in everything), "control: a unit has a verdict"
            assert any(hit.get("categories") for hit in everything), "control: a unit has two categories"
            assert any("[[" in hit["excerpt"] for hit in everything), "control: a unit has a link"
            assert any(len(hit["excerpt"]) == 320 for hit in everything), "control: a unit is cut"

            decisions = [hit["excerpt"] for page in walks[json.dumps({"limit": 3, "options": {"kinds": ["Decisions", "claim"]}})]
                         for hit in page["hits"]]
            assert decisions and not any("sent" in text for text in decisions), "control: a unit is kept out of the list"
            with closing(sqlite3.connect(f"file:{connection.store_path(service.root)}?mode=ro", uri=True)) as store:
                [held] = store.execute("SELECT COUNT(*) FROM semantic_units WHERE content LIKE '%A sent decision%'")
            assert held[0] == 1, "control: the store holds it"

            facts = {"limit": 2, "options": {"categories": ["fact"]}}
            more = (await python_search(client, facts))["continuation"]
            ranked = (await python_search(client, {"query": "quay", "limit": 1})).get("continuation")
            assert ranked and ranked.startswith("rp1."), ranked
            # The tier of a widened list in the value of an exact one, which is spelled as such a list spells it.
            text = more.removeprefix("ul1.").upper()
            request = json.loads(base64.b32decode(text + "=" * (-len(text) % 8)))["r"]
            tiered = unit_listing.encode(dataclasses.replace(unit_listing.decode(more, request), tier=0), request)
            for args in (
                {**facts, "more": more, "limit": 3}, {**facts, "more": more.upper()}, {**facts, "more": f"{more}="},
                {**facts, "more": ""}, {**facts, "more": ranked}, {**facts, "more": tiered}, {**facts, "more": more, "query": ""},
                {**facts, "more": more, "options": {"categories": ["facts"]}},
            ):
                assert "error" in await python_search(client, args) or "query" in args, args
                if "query" not in args:
                    await refused(service, args)
            for args in (
                {**facts, "query": "quay"}, {**facts, "detail": "full"}, {**facts, "types": ["insight"]}, {**facts, "tags": []},
                {**facts, "projects": ["yard"]}, {**facts, "file_types": ["image"]}, {**facts, "deep": True},
                {**facts, "filters": {"unit.kind": "decision"}}, {**facts, "limit": 0}, {**facts, "limit": 2.0},
                *({"options": {"categories": ["fact"], **options}} for options in (
                    {"mode": "keyword"}, {"mode": "hybrid"}, {"result_level": "unit"}, {"relations": ["supports"]},
                    {"people": ["Ada"]}, {"widen_categories": True}, {"kinds": []},
                    {"scope": "yard"}, {"prefer_active": False}, {"file_types": ["image"]})),
                *({"options": {"categories": categories}} for categories in (
                    [], ["fact"] * 65, ["fact", 1], ["1 fact"], [""], ["x" * 65], "fact", ["yard rule"],
                    # Python checks a label again after its NFKC form and case fold.
                    ["\u0130x"], ["\u0140"], ["a\uff9e"], ["\u00df" * 33])),
                # Python refuses a null under a name that it does not know.
                {**facts, "nope": None}, {"options": {"categories": ["fact"], "nope": None}},
                {"options": {"categories": ["fact"], "temporal": None}},
                # A forged place past any list: Python counts on, the engine would leave an i64.
                {**facts, "more": unit_listing.encode(dataclasses.replace(
                    unit_listing.decode(more, request), position=2**63 - 5), request)},
            ):
                await refused(service, args)
            await refused(service, facts, release_gate=1000)
            # The store keeps no bytes of a page outside the managed folder, so no record can name its revision.
            await refused(service, {"options": {"categories": ["fact"], "scope": "vault"}}, "page_unported")
            short = await same_page(client, service, {"options": {"categories": ["harbour_rule"]}})
            assert short["hits"] and short["near_categories"], "control: Python names the categories near a list this short"

            # Python finds a unit again by its line counted by "\n" alone, so it drops each unit of a page that breaks a
            # line otherwise; two copies of a page under one id give their units one reference, of which it keeps one.
            odd = {f"{FOLDER}/Odd line {name}.md": f"---\nexomem_id: 00000000-0000-4000-8000-00000000009{number}\n---\n\n"
                   f"# Odd line {name}\n\nText{mark}here.\n\n" + "".join(f"- [{name}] line {line}\n" for line in range(4))
                   for number, (name, mark) in enumerate((("public0", "\u2028"), ("public1", " ")), start=3)}
            odd |= {f"{FOLDER}/Twin day {name}.md": "---\nexomem_id: 00000000-0000-4000-8000-000000000095\n"
                    f"updated: {updated}\n---\n\n# Twin day {name}\n\n- [twin day] same ^one\n- [twin day] other ^two\n"
                    for name, updated in (("A", "2025-07-01"), ("B", "2025-06-01"))}
            for path, text in odd.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(odd))
            for categories in (["public0"], ["twin day"]):
                await refused(service, {"limit": 50, "options": {"categories": categories}}, "page_unported")
                assert "error" not in await python_search(client, {"limit": 50, "options": {"categories": categories}})
            await same_page(client, service, {"limit": 50, "options": {"categories": ["public1"]}})

            # A list goes on after a save, and says so to its end.
            first = await same_page(client, service, facts)
            late = f"{FOLDER}/Late log.md"
            await asyncio.to_thread(save, service.root, late, "---\nexomem_id: 00000000-0000-4000-8000-000000000091\nupdated: 2026-01-01\n---\n\n# Late log\n\n- [fact] A late fact\n")
            await settled(service.root, [late])
            walk = [await same_page(client, service, {**facts, "more": first["continuation"]})]
            while token := walk[-1].get("continuation"):
                walk.append(await same_page(client, service, {**facts, "more": token}))
            assert all(page["list_changed"] and not page["total_exact"] for page in walk) and len(walk) > 3
            assert walk[-1]["next_action"]["state"] == "list_changed"

            # A unit of a project's own category is read by the page's project, which the engine does not know.
            yard = f"{FOLDER}/Yard log.md"
            await asyncio.to_thread(save, service.root, yard, "---\nexomem_id: 00000000-0000-4000-8000-000000000092\nproject: yard\n---\n\n# Yard log\n\n- [fact, yard rule] A rule\n")
            await settled(service.root, [yard])
            await refused(service, {"options": {"categories": ["fact"]}}, "page_unported")
            await same_page(client, service, {"options": {"categories": ["signal"]}})

            # A page without an id of its own goes by its path, which the engine does not spell.
            plain = f"{FOLDER}/Plain log.md"
            await asyncio.to_thread(save, service.root, plain, "# Plain log\n\n- [claim] No id\n")
            await settled(service.root, [plain])
            await refused(service, {"limit": 250, "options": {"kinds": ["observation"]}}, "page_unported")

            # A pass that reads pages again for categories beyond an earlier limit has not reached every page.
            with closing(sqlite3.connect(connection.store_path(service.root), isolation_level=None)) as store:
                store.execute("INSERT INTO store_meta(key, value) VALUES (?, ?)", (rederive.CATEGORY_LIMIT_PASS, "Knowledge Base"))
                await refused(service, {"options": {"categories": ["signal"]}}, "rows_outdated")
                store.execute("DELETE FROM store_meta WHERE key = ?", (rederive.CATEGORY_LIMIT_PASS,))
            await same_page(client, service, {"options": {"categories": ["signal"]}})

            # An access file that closes a folder keeps its units out of Python's list alone.
            closed = kbdir.managed_root(service.root) / access.ACCESS_FILENAME
            closed.write_text("excluded: [Notes/Insights]\n", encoding="utf-8")
            await refused(service, {"options": {"categories": ["signal"]}}, "governance")
            assert (await python_search(client, {"options": {"categories": ["signal"]}}))["hits"] == []
            closed.unlink()
            # No label of a registry with an error is sure.
            await asyncio.to_thread(save, service.root, f"{SCHEMA}/semantic-language-registry.yaml",
                                    OVERLAY.replace("{description: A rule of the harbour, aliases: [quay rule]}", "[a rule]"))
            await settled(service.root, [])
            assert read_engine_search_state.search_frame_state(service.root)["listing"]["invalid"]
            await refused(service, {"options": {"categories": ["signal"]}})

            # A rule may keep a folder's pages from their owner too, so the engine stays out of the whole vault.
            for folder, text in GOVERNED.items():
                file = policy.governance_root(service.root) / folder / "owner.yaml"
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text, encoding="utf-8")
            await refused(service, {"options": {"categories": ["signal"]}}, "governance")

    asyncio.run(scenario())


def test_the_categories_near_a_short_list_and_in_use_have_pythons_bytes(service):
    """Catches a near category that Python does not name, one with another count, reason or place, a list that counts
    another thing than a search would find, and a count that is served although Python says something else beside it."""

    async def scenario():
        async with serving() as client:
            await asyncio.to_thread(save, service.root, f"{SCHEMA}/semantic-language-registry.yaml", OVERLAY)
            await without_units(client, service)
            await settled(service.root, [])
            await current(service.root)
            nothing = await same_count(client, service, {})
            assert nothing["user_summary"] == "No categories are in use in this scope.", nothing

            pages = {path: text for path, text in {**unit_pages(), **counted_pages()}.items() if path.startswith("Knowledge Base/")}
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(pages))
            await current(service.root)
            untied = await same_page(client, service, {"options": {"categories": ["bird"]}})
            assert "widen_categories" not in untied["user_summary"] and untied["next_action"]["state"] == "search_miss", untied
            assert [entry["why"] for entry in untied["near_categories"][:2]] == ["spelled like bird"] * 2, untied

            await tied_up(client, TIES)
            await settled(service.root, [])
            assert len(read_engine_search_state.search_frame_state(service.root)["near"]["ties"]) == 6
            tied = await same_page(client, service, {"options": {"categories": ["bird"]}})
            assert {entry["category"]: entry["why"] for entry in tied["near_categories"]} == {
                "tern": "a kind of bird", "omen": "related to bird", "harbour_rule": "a kind of bird",
                "sandwich_tern": "a kind of bird", "bard": "spelled like bird"}, tied
            assert tied["user_summary"].endswith("search again with widen_categories."), tied
            shapes = [
                *({"options": {"categories": categories}} for categories in (
                    ["omen"], ["Bir", "bird"], ["bird", "bir"], ["quay rule"], ["rare_bird"], ["caf\u00e9"], ["cafe"], ["STRASSE"],
                    ["\u6e2f\u53e3"], ["level_2"], ["luck", "omen", "luck"], ["zzzzzzzzz"])),
                {"options": {"categories": ["bird"], "scope": "vault"}}, {"options": {"categories": ["bird"], "kinds": ["decision"]}},
                {"query": " ", "limit": 1, "options": {"categories": ["sandwich tern", "bard"]}},
                {"options": {"categories": ["fact"], "kinds": ["claim"]}}, {"options": {"categories": ["bird"], "kinds": ["gannet"]}},
            ]
            walks = [await every_page(client, service, shape) for shape in shapes]
            # Three matches are no short list, and no category has a unit of a kind that no unit has.
            plain = [shape["options"] for shape, walk in zip(shapes, walks, strict=True) if "near_categories" not in walk[0]]
            assert plain == [{"categories": ["omen"]}, {"categories": ["quay rule"]}, {"categories": ["luck", "omen", "luck"]},
                             {"categories": ["fact"], "kinds": ["claim"]}, {"categories": ["bird"], "kinds": ["gannet"]}], plain
            assert any(page.get("offset") and "near_categories" in page for walk in walks for page in walk), "control: a later page"
            alone = await same_page(client, service, {"options": {"categories": ["bird"], "kinds": ["gannet"]}})
            assert "near_categories" not in alone, "control: no category in use has a unit of that kind"
            assert "near_categories" not in await same_page(client, service, {"options": {"kinds": ["gannet"]}})

            whole = await same_count(client, service, {})
            held = {entry["category"]: entry["count"] for entry in whole["categories_in_use"]}
            assert held.keys() >= {"tern", "finding", "rare_bird", "strasse", "harbour_rule", "\u6e2f\u53e3", "level_2"}, held
            assert not any(name in key for name in ("2025", "gull", "\u0440\u0435\u0448") for key in held), held
            assert (held["tern"], whole["categories_beyond_pool"], whole["categories_not_counted"]) == (5, 0, 0), whole
            for options in (
                {"scope": "vault"}, {"scope": "kb", "rerank": False}, {"kinds": ["decision"]}, {"kinds": ["gannet"]},
                {"categories": ["tern", "omen", "Tern"]}, {"categories": ["zzz"]}, {"categories": ["quay rule", "facts"], "kinds": ["observation"]},
            ):
                await same_count(client, service, options)
            await same_count(client, service, {}, query=" \n", limit=7, detail="compact", filters={})
            # One list of units whose options name the switch without setting it.
            await same_page(client, service, {"options": {"categories": ["tern"], "list_categories": False}})

            listed = {"options": {"list_categories": True}}
            for args in (
                {**listed, "query": "quay"}, {**listed, "more": "ul1.x"}, {**listed, "detail": "full"}, {**listed, "projects": ["yard"]},
                {**listed, "types": ["insight"]}, {**listed, "filters": {"unit.kind": "decision"}},
                *({"options": {"list_categories": True, **options}} for options in (
                    {"result_level": "page"}, {"result_level": "unit"}, {"widen_categories": True}, {"relations": ["supports"]},
                    {"people": ["Ada"]}, {"mode": "keyword"}, {"categories": []}, {"categories": ["7"]}, {"categories": ["yard rule"]})),
                {"options": {"list_categories": "true"}}, {"options": {"categories": ["bird"], "widen_categories": True}},
                {"projects": ["yard"], "options": {"categories": ["bird"]}}, {"query": "tern", "options": {"categories": ["bird"]}},
            ):
                await refused(service, args)

            # What Python says of counts that its clock cut depends on that clock, and ties that it could not read are none.
            near = read_engine_search_state.search_frame_state(service.root)["near"]
            short = {"options": {"categories": ["bird"]}}
            for args in (listed, short):
                await refused(service, args, "deadline", near={**near, "count_seconds": 0.0})
            await refused(service, short, "registry_skew", near={**near, "ties": None})

            # More categories than one request counts, all used once: the last ones by name are left out.
            many = f"{FOLDER}/Many.md"
            await asyncio.to_thread(save, service.root, many, "---\nexomem_id: 00000000-0000-4000-8000-000000000300\n---\n\n# Many\n\n"
                                    + "\n".join(f"- [zone {number:03d}] Zone {number}" for number in range(70)) + "\n")
            await settled(service.root, [many])
            cut = await same_count(client, service, {})
            assert cut["categories_beyond_pool"] > 5 and "less used in the vault were not counted" in cut["user_summary"], cut
            assert "zone_069" not in {entry["category"] for entry in cut["categories_in_use"]}
            await same_count(client, service, {"categories": [f"zone {number:03d}" for number in range(6, 70)]})
            await same_page(client, service, {"options": {"categories": ["zone_999"]}})

            # A rule that shows the owner less of one folder changes every count of it.
            before = await python_search(client, listed)
            for folder, text in GOVERNED.items():
                file = policy.governance_root(service.root) / folder / "owner.yaml"
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text, encoding="utf-8")
            for args in (listed, short):
                await refused(service, args, "governance")
            assert await python_search(client, listed) != before, "control: the rule changes what Python counts"

    asyncio.run(scenario())


def test_the_invented_vaults_of_the_near_categories_have_pythons_bytes(service):
    """Catches a reply that is not the one that `tests/fixtures/near_categories` holds for another engine."""

    async def scenario():
        async with serving() as client:
            await without_units(client, service)
            held = json.loads((REPOSITORY / "tests" / "fixtures" / "near_categories" / "short_exact_reply.json").read_text("utf-8"))
            pages = {}
            for at, (name, (category, count, _project)) in enumerate(sorted(held["vault"].items()), 1):
                lines = "\n".join(f"- [{category}] {name} statement {number} ^{name}{number}" for number in range(count))
                pages[f"{FOLDER}/{name}.md"] = (
                    f"---\nexomem_id: 00000000-0000-4000-8000-{at:012d}\ntype: insight\nupdated: 2026-11-0{at}\n---\n\n# {name}\n\n{lines}\n")
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(pages))
            await current(service.root)
            reply = await same_page(client, service, {"options": {"categories": held["request"]["categories"]}})
            pinned = {name: value for name, value in held["reply"].items() if name != "hit_count"}
            assert {name: reply[name] for name in pinned} == pinned and len(reply["hits"]) == held["reply"]["hit_count"]
            # `category_list_reply.json` filters by a project, which is Python's; the whole vault has a list of the same form.
            listed = await same_count(client, service, {})
            assert listed["user_summary"] == "Found 3 categories in use: aim (12), rule (4), shop_goal (3).", listed

    asyncio.run(scenario())
