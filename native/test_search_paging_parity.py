"""Page through ranked searches with Python and with the built read engine, and compare each page.

Python is the oracle: a page must have the same bytes from both, its `more` value included, and leave the same row in the
log. A value that no page follows from gets Python's refusal, word for word.

Run it as ``test_search_parity.py``: ``PYTHONPATH=tests pytest -p conftest native/test_search_paging_parity.py``.
"""

from __future__ import annotations

import asyncio
import base64
import collections
import dataclasses
import json
import random
import sqlite3
import sys
from contextlib import closing, contextmanager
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
    same_error,
    same_search,
    serving,
    settled,
    with_a_collection,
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

#: The cases of the paged fixture that the engine leaves to Python, each with why.
REFUSED = {
    "search-list-categories-not-countable": "Python searches for pages before it says that they have no count",
    "search-widened-page-search": "Python searches for pages and says that it widened nothing",
    "search-widened-no-complete-list": "Python ranks the units for such a value and makes no list",
    **dict.fromkeys(("search-widened-relation-check", "search-widened-dimension-check"),
                    "Python tests each unit for something that the engine does not read"),
}

#: The cases that Python answers with an error.
ERRORS = {
    "search-ranked-continuation-not-minted", "search-unit-list-continuation-not-minted",
    "search-continuation-of-another-search", "search-continuation-this-search-cannot-continue",
    "search-list-categories-invalid-category", "search-list-categories-no-category-name", "search-list-categories-with-query",
    "search-list-categories-with-more", "search-list-categories-too-many",
    "search-widen-with-list-categories", "search-widen-without-categories", "search-widen-passage",
}

FOLDER = "Knowledge Base/Notes/Insights"
SCHEMA = "Knowledge Base/_Schema"
#: A vocabulary with a category and a kind of its own, and one of each that holds on the pages of one project only.
OVERLAY = """schema_version: 1
categories:
  harbour_rule: {description: A rule of the harbour, aliases: [quay rule]}
  yard_rule: {description: A rule of one project, aliases: [yard law], scope: {projects: [yard]}}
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
        f"{FOLDER}/Case log.md": page("Case log", "- [lamp name] The \u0160ilma lamp\n- [lamp name] The \u0161ilma lamp", updated="2024-01-02"),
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
    options = args.get("options", {})
    if options.get("list_categories"):
        same_count(oracle, served, row, shape or json.dumps(args))
    elif options.get("categories") or options.get("kinds") or options.get("result_level") == "unit":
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


def same_count(oracle: dict, served: read_engine_client.EngineReply, logged: dict | None, shape: str) -> None:
    """`same_search` for the numbers of the categories, which name no page. Python logs the one search that it counts them by."""
    assert (served.status, served.reason, served.records) == ("served", None, []), (shape, oracle)
    assert json.dumps(served.reply) == json.dumps(oracle), shape
    assert served.intents == ([{"kind": "query_log", **logged}] if logged else []), shape


async def refused_alike(client, service, args: dict) -> dict:
    """Python's refusal of a search that the engine, asked first, refuses in the same words."""
    served = await asyncio.to_thread(engine_search, service.engine, service.root, args)
    before = len(logged_searches(service.log))
    oracle = await python_search(client, args)
    same_error(oracle, served, logged_searches(service.log)[before:], json.dumps(args))
    return oracle["error"]


async def refused(service, args: dict, reason: str = "args_unported", **search) -> None:
    served = await asyncio.to_thread(engine_search, service.engine, service.root, args, **search)
    options = args.get("options") or {}
    units = ((args.get("query") or "").strip() and options.get("mode") != "keyword"
             and (options.get("categories") or options.get("kinds")))
    # A search that ranks units by words names one reason for every argument that it leaves to Python.
    named = "unit_search_unported" if units and reason.startswith("args_unported") else reason
    assert (served.status, served.reason, served.reply) == ("not_served", named, None), args


async def every_page(client, service, args: dict) -> list[dict]:
    """Each page of the search, from the first to the one that names no other."""
    pages = [await same_page(client, service, args)]
    while more := pages[-1].get("continuation"):
        assert len(pages) < 30, args
        pages.append(await same_page(client, service, {**args, "more": more}))
    return pages


@contextmanager
def pool_of(depth: int, monkeypatch):
    """Rank no deeper than `depth`, so that a small vault holds more than a search can reach."""
    with monkeypatch.context() as shallow:
        shallow.setattr(ranked_paging, "POOL_DEPTH", depth)
        read_engine_search_state._paging.cache_clear()
        try:
            yield
        finally:
            read_engine_search_state._paging.cache_clear()


async def gate(client, root: Path, path: str, text: str) -> None:
    """Let the release gate act, in a vault that also has a page in the trash."""
    await with_a_collection(client, root)
    await asyncio.to_thread(save, root, path, text)
    await settled(root, [path])
    deleted = await call(client, "manage_memory", {"operation": "files.delete", "arguments": {
        "path": path, "confirm": True, "allow_curated": True, "force_orphan": True}})
    await settled(root, [])
    assert not (root / path).exists(), deleted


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
            assert REFUSED.keys() | ERRORS <= {case.id for case in asked}
            pages = {}
            for case in asked:
                args = await continued(case.args)
                if case.id in REFUSED:
                    await refused(service, args)
                elif case.id in ERRORS:
                    await refused_alike(client, service, args)
                else:
                    pages[case.id] = await same_page(client, service, args, case.id)
            shown = {name.removeprefix("search-ranked-"): page for name, page in pages.items()}
            assert shown["first-page"]["continuation"] and "offset" not in shown["first-page"]
            assert shown["continued-page"]["offset"] == 2 and shown["changed"]["list_changed"] is True
            assert shown["last-page"]["more_may_match"] is False
            assert shown["continued-empty"]["hits"] == [] and "next_action" not in shown["continued-empty"]
            assert shown["page-without-seen-hits-empty"]["next_action"]["state"] == "search_miss"

    asyncio.run(scenario())


@pytest.mark.parametrize("gated", (False, True))
def test_every_page_of_a_search_has_pythons_bytes(service, monkeypatch, gated):
    """Catches a page that drops an argument from its value, that repeats or loses a hit, that shows the picture or the
    evidence of a hit on another page, or that misses the end of the pool. While the release gate acts Python ranks more
    hits than it shows, and a page that is cut from the wrong ones begins or ends elsewhere."""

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
            if gated:
                await gate(client, service.root, f"{FOLDER}/Gull gone.md", "# Gull gone\n\nGull gull gull. See [[Gull tally 1]].\n")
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
                await refused_alike(client, service, args)
            await same_page(client, service, {**first, "more": more, "detail": "full"})

            # A pool as deep as it can be leaves no value behind it: at page one, and at the last page of it.
            with pool_of(5, monkeypatch):
                [whole] = await every_page(client, service, {"query": "gull", "limit": 5})
                # A page with a file to look at says so before it says to narrow the search.
                assert "continuation" not in whole and whole["more_may_match"], whole
                assert whole["next_action"]["state"] in {"narrow_search", "media_view"}, whole
                *_, last = await every_page(client, service, {"query": "gull tally", "limit": 2})
                assert last["offset"] and last["more_may_match"] and "continuation" not in last, last

            # The ranking moves between two pages, and each later page says so.
            second = await same_page(client, service, {**first, "more": more})
            await asyncio.to_thread(save, service.root, f"{FOLDER}/Gull gull.md", "# Gull gull\n\nGull gull gull gull.\n")
            await settled(service.root, [f"{FOLDER}/Gull gull.md"])
            await asyncio.to_thread(find.await_query_resolver_build, service.root, 60)
            third = await same_page(client, service, {**first, "more": second["continuation"]})
            assert third["list_changed"] and "To start over" in third["next_action"]["say"], third
            fourth = await same_page(client, service, {**first, "more": third["continuation"]})
            assert fourth["list_changed"], fourth
    asyncio.run(scenario())


def test_a_drawn_value_gets_pythons_page_or_its_refusal(service, monkeypatch):
    """Catches a value that one side takes and the other refuses, and a refusal in the words of another one."""
    digests, digest = [], unit_listing.request_digest
    monkeypatch.setattr(unit_listing, "request_digest", lambda fields: digests.append(digest(fields)) or digests[-1])
    rng = random.Random(20261228)

    def edited(value: str) -> str:
        at = rng.randrange(len(value))
        return rng.choice((
            value[:at], value[at:], f"{value[:at]}{rng.choice('a27z=A1')}{value[at + 1:]}", value + rng.choice("a= "),
            value.replace("rp1.", "ul1.").replace("ul1.", rng.choice(("ul1.", "rp1.")), 1), value.upper(), "harbor"))

    async def scenario():
        async with serving() as client:
            await call(client, "create_note", {
                "title": "Gull watch", "type": "insight", "unlinked_reason": "standalone",
                "content": "Gull watch notes.\n\n## Observations\n- [fact] A gull sat on the quay"})
            pages = {f"{FOLDER}/Gull tally {number}.md": (
                f"---\ntype: insight\nupdated: 2025-01-{number:02d}\n---\n\n# Gull tally {number}\n\n"
                f"{'A gull rested. ' * number}\n\n- [fact] Gull {number} rested\n") for number in range(1, 8)}
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(pages))
            await current(service.root)
            facts = {"options": {"categories": ["fact"]}}
            shapes = [{"limit": 2, **shape} for shape in (
                {"query": "gull"}, {"query": "gull", "types": ["insight"]}, {"query": ""}, facts, {"query": "gull", **facts})]
            values = []
            for shape in shapes:
                values.append((await python_search(client, shape))["continuation"])
                # The value of a complete list for the search, which only the search with a list gives.
                values.append(unit_listing.encode(unit_listing.Cursor(2, "0" * 16, (0, "2025-01-06", "Gull.md", 0)), digests[-1]))
            answers = collections.Counter()
            for _ in range(240):
                value = rng.choice(values)
                args = {**rng.choice(shapes), "more": edited(value) if rng.randrange(3) == 0 else value}
                served = await asyncio.to_thread(engine_search, service.engine, service.root, args)
                oracle = await python_search(client, args)
                assert served.status == "served", (served.reason, args)
                assert json.dumps(served.reply) == json.dumps(oracle), args
                answers[oracle.get("error", {}).get("message", "a page")] += 1
            assert len(answers) == 4 and min(answers.values()) > 5, answers

    asyncio.run(scenario())


@pytest.mark.parametrize("gated", (False, True))
def test_the_deepest_page_is_a_hundred_hits(service, gated):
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
            if gated:
                await gate(client, service.root, f"{FOLDER}/Tern gone.md", "# Tern gone\n\nA tern. A tern.\n")
            await current(service.root)
            for limit in (100, 250):
                whole = await same_page(client, service, {"query": "tern", "limit": limit})
                assert len(whole["hits"]) == 100 and whole["next_action"]["state"] == "narrow_search", whole["user_summary"]
            first, second = await every_page(client, service, {"query": "tern", "limit": 60})
            assert (len(first["hits"]), len(second["hits"])) == (60, 40), second["user_summary"]
            assert second["more_may_match"] and second["next_action"]["state"] == "narrow_search"

    asyncio.run(scenario())


async def tie(client, *entries: tuple[str, str, str], accept: bool = True) -> None:
    """Save ties between categories, given as (kind of tie, from, to), as an owner does: proposed first, then accepted."""
    attributes = [{"tie_kind": kind, "from": start, "to": end, "review": "proposed"} for kind, start, end in entries]
    for given in [attributes, [{"review": "accepted"}] * len(entries)][:1 + accept]:
        held = await call(client, "inspect_memory", {"operation": "schema.inspect", "arguments": {"subject": "category-ties"}})
        proposal = {"upsert": {f"{start.replace('_', '-')}-{end.replace('_', '-')}": {"attributes": changed}
                               for (_, start, end), changed in zip(entries, given, strict=True)}}
        await call(client, "manage_memory", {"operation": "schema.save", "arguments": {
            "subject": "category-ties", "expected_hash": held.get("result", held)["content_hash"], "proposal": proposal,
            "why": "Invented ties."}})


#: A chain of narrower categories, and two categories that stand beside another one.
TIES = (("kind_of", "tern", "bird"), ("kind_of", "arctic_tern", "tern"), ("kind_of", "gull", "bird"),
        ("related", "tern", "weather"), ("related", "harbour_rule", "weather"))
#: Labels that these ties join, that are spelled like one another, that are used most, and that no page has.
TIED = ("bird", "tern", "terns", "arctic tern", "gull", "weather", "wether", "quay rule", "boat", "boats", "tide", "sea bird", "fact")


@pytest.mark.parametrize("gated", (False, True))
def test_a_list_names_the_categories_near_it_and_adds_the_tied_ones_as_python_does(service, gated):
    """Catches a list that puts a unit of a tied category among those of the asked one, that follows a tie the wrong way or
    one that nobody accepted, and a short list that names another category, number or reason than Python."""
    rng = random.Random(20251016)
    seen: collections.Counter = collections.Counter()

    def drawn() -> dict:
        options = {"categories": rng.sample((*TIED, "nowhere"), rng.choice((1, 1, 1, 2)))}
        args = {"limit": rng.choice((1, 2, 3, 10, 100)), "options": options}
        if rng.random() < 0.6:
            options["widen_categories"] = True
        if rng.random() < 0.15:
            options["kinds"] = rng.choice((["observation"], ["decision", "observation"]))
        if rng.random() < 0.15:
            args["types"] = [rng.choice(("insight", "pattern", "entity"))]
        if rng.random() < 0.25:
            args["projects"] = ["yard"]
        if rng.random() < 0.1:
            args["filters"] = {"page.status": {rng.choice(("$eq", "$ne")): rng.choice(("draft", "superseded"))}}
        if rng.random() < (0.7 if "projects" in args else 0.4):
            args["query"] = rng.choice(("a", "seen", "7", "quay", "gannet"))
            if rng.random() < 0.6:
                options["mode"] = "keyword"
        return args

    async def scenario():
        async with serving() as client:
            await asyncio.to_thread(save, service.root, f"{SCHEMA}/semantic-language-registry.yaml", OVERLAY)
            await call(client, "create_note", {
                "title": "Quay watch", "type": "insight", "unlinked_reason": "standalone",
                "content": "Quay watch.\n\n## Observations\n- [fact] A watch was kept"})
            pages = {}
            for number in range(14):
                front = {"type": rng.choice(("insight", "pattern")), "updated": f"2025-02-{rng.randint(1, 5):02d}"}
                front |= rng.choice(({}, {}, {"project": "yard"}, {"status": "draft"}, {"status": "superseded"}))
                units = "".join(f"- [{', '.join(rng.sample(TIED, rng.choice((1, 1, 2))))}] Seen {number} {line} at the quay\n"
                                for line in range(rng.randint(1, 5)))
                units += rng.choice(("", f"\n## Decision\n\n- category: {rng.choice(TIED)}\n\nA decision of day {number}.\n"))
                pages[f"{FOLDER}/Day {number}.md"] = "".join([f"---\nexomem_id: 00000000-0000-4000-8000-0000000001{number:02d}\n", *(
                    f"{key}: {value}\n" for key, value in front.items()), f"---\n\n# Day {number}\n\n{units}"])
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(pages))
            if gated:
                await gate(client, service.root, f"{FOLDER}/Day gone.md", "# Day gone\n\n- [tern] A tern gone\n- [wether] Gone\n")
            await current(service.root)

            async def walk(args: dict) -> None:
                for page in await every_page(client, service, args):
                    words = args.get("query") and args["options"].get("mode") != "keyword"
                    kind = "widened" if args["options"].get("widen_categories") else "exact"
                    seen[f"{kind} ranked" if words else kind] += 1
                    seen["later page"] += "offset" in page
                    if not words and "to no project" in page.get("notice", ""):
                        seen["beside a project"] += 1
                    seen["related"] += any("related_reason" in hit for hit in page["hits"])
                    seen["both tiers"] += 0 < sum("related_reason" in hit for hit in page["hits"]) < len(page["hits"])
                    for near in page.get("near_categories", ()):
                        seen["not counted" if near["count"] is None else near["why"].split(" ")[0]] += 1

            # Without a tie a widened list holds what the exact one does.
            await same_page(client, service, {"options": {"categories": ["bird"], "widen_categories": True}})
            await tie(client, *TIES)
            await tie(client, ("kind_of", "boat", "bird"), accept=False)
            await settled(service.root, [])
            beside = [{"limit": limit, "query": "seen", "projects": ["yard"], "options": {"categories": ["gull"], "mode": "keyword"}}
                      for limit in (1, 10, 100)]
            tiered = [{"limit": 100, "options": {"categories": [name], "widen_categories": True}} for name in ("bird", "tern", "weather")]
            for args in (*(drawn() for _ in range(70)), *beside, *tiered):
                await walk(args)
            assert all(seen[name] > 2 for name in (
                "widened", "exact", "widened ranked", "exact ranked", "later page", "related", "both tiers", "a", "spelled",
                "often", "not counted", "beside a project")), f"control: {seen}"

            # The order holds two tiers, so a tie that comes or goes between two pages moves the list.
            wide = {"limit": 2, "options": {"categories": ["bird"], "widen_categories": True}}
            first = await same_page(client, service, wide)
            await tie(client, ("kind_of", "fact", "bird"))
            await settled(service.root, [])
            assert (await same_page(client, service, {**wide, "more": first["continuation"]}))["list_changed"]
            exact = {"limit": 2, "options": {"categories": ["fact"]}}
            value = (await same_page(client, service, exact))["continuation"]
            for args in ({**exact, "more": first["continuation"]}, {**wide, "more": value}, {**wide, "more": first["continuation"], "limit": 3}):
                await refused_alike(client, service, args)

            # More tied categories than a search covers: the reply says how many it left out.
            many = [f"k{number:03d}" for number in range(66)]
            pool = f"{FOLDER}/Rock pool.md"
            await asyncio.to_thread(save, service.root, pool, "# Rock pool\n\n- [pool] A pool\n" + "".join(f"- [{name}] One crab\n" for name in many))
            await tie(client, *(("kind_of", name, "pool") for name in many))
            await settled(service.root, [pool])
            whole = await same_page(client, service, {"limit": 100, "options": {"categories": ["pool"], "widen_categories": True}})
            assert len(whole["hits"]) == 64 and "left out" in whole["user_summary"], whole["user_summary"]

            # Python lists such a long list in part from the store, which the engine does not do.
            await asyncio.to_thread(save, service.root, pool, "# Rock pool\n\n- [pool] A pool\n" + "- [k001] A crab\n" * 1001)
            await settled(service.root, [pool])
            await refused(service, {"options": {"categories": ["pool"], "widen_categories": True}}, "not_ported")

    asyncio.run(scenario())


@pytest.mark.parametrize("gated", (False, True))
def test_the_numbers_of_the_categories_are_pythons(service, gated):
    """Catches a number that counts another unit than Python's, a category that is left out or added, and a request that
    Python refuses."""

    async def scenario():
        async with serving() as client:
            await asyncio.to_thread(save, service.root, f"{SCHEMA}/semantic-language-registry.yaml",
                                    OVERLAY.replace("  yard_rule: {description: A rule of one project, aliases: [yard law], scope: {projects: [yard]}}\n", ""))
            await call(client, "create_note", {
                "title": "Quay watch", "type": "insight", "unlinked_reason": "standalone",
                "content": "Quay watch.\n\n## Observations\n- [fact] A watch was kept"})

            async def count(args: dict, options: dict) -> tuple[dict, bool]:
                """Python's numbers, which the engine gave before in the same bytes, and whether Python logged a search."""
                args = {**args, "options": {"list_categories": True, **options}}
                served = await asyncio.to_thread(engine_search, service.engine, service.root, args)
                before = len(logged_searches(service.log))
                oracle = await python_search(client, args)
                logged = logged_searches(service.log)[before:]
                same_count(oracle, served, *logged or [None], json.dumps(args))
                return oracle, bool(logged)

            # Two pages under one id, and a page whose units have one name twice, count as Python counts them.
            pages = unit_pages() | {
                f"{FOLDER}/Slip log.md": "---\nexomem_id: 00000000-0000-4000-8000-000000000081\nproject: yard\n---\n\n# Slip log\n\n"
                "- [fact] One name ^slip\n- [fact] The same name ^slip\n- [risk] No name\n\n## Tide\n\n- id: slip\n- category: risk\n\nNo known heading.\n"}
            del pages["Loose/Outside.md"]
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(pages))
            if gated:
                await gate(client, service.root, f"{FOLDER}/Gone log.md", "# Gone log\n\n- [fact] A gone fact\n- [signal] A gone lamp\n")
            await current(service.root)

            whole, _ = await count({}, {})
            numbers = {entry["category"]: entry["count"] for entry in whole["categories_in_use"]}
            assert numbers["signal"] == 23 and numbers.keys() >= {"fact", "decision", "harbour_rule"}, numbers
            listed = (await python_search(client, {"limit": 100, "options": {"categories": ["decision"]}}))["hits"]
            assert numbers["decision"] == len(listed) + 1, "control: Python counts a unit that no list shows"
            assert whole["categories_beyond_pool"] == 0 and whole["user_summary"].endswith("and more."), whole
            for args, options in (
                ({"query": " \n"}, {"rerank": False, "result_level": "unit"}), ({}, {"scope": "vault", "mode": "keyword"}), ({"limit": 1}, {"categories": []}),
                ({"limit": 50}, {"categories": ["Facts", "quay rule", "fact", ""]}), ({}, {"categories": ["gannet"], "widen_categories": False}),
                ({}, {"kinds": ["Decisions", "claim"]}), ({}, {"kinds": ["observation"], "categories": ["fact", "decision", "claim"]}),
                ({"types": ["pattern"]}, {}), ({"tags": ["nowhere"]}, {}), ({"projects": ["yard"]}, {}), ({"projects": ["nowhere"]}, {"categories": ["fact"]}),
                ({"filters": {"page.status": {"$ne": "superseded"}}}, {}), ({"filters": {"page.status": {"$eq": "draft"}}}, {"categories": ["fact", "decision"]}),
            ):
                reply, logged = await count(args, options)
                assert reply["categories_not_counted"] == 0 and logged, (args, options, reply)
            assert not (await count({}, {"result_level": "passage"}))[1]
            assert (await count({}, {"kinds": ["gannet"]}))[0]["user_summary"] == "No categories are in use in this scope."

            # An address that a statement of another page had before still belongs to that one: neither a number nor a
            # search takes the statement that has the name now.
            facts, held = {"categories": ["fact"]}, "exomem://memory/00000000-0000-4000-8000-000000000001#closes"
            shown = await same_page(client, service, {"query": "quay closes six", "options": facts})
            assert any(hit["unit_ref"].endswith("#closes") for hit in shown["hits"]), shown
            with closing(sqlite3.connect(connection.store_path(service.root), timeout=30)) as store, store:
                store.execute("INSERT INTO store_unit_ids VALUES ('earlier', ?, NULL, 'closes')", (f"{FOLDER}/Old log.md",))
                store.execute("INSERT INTO store_unit_aliases VALUES (?, 'earlier')", (held,))
            left, _ = await count({}, facts)
            assert left["categories_in_use"] == [{"category": "fact", "count": numbers["fact"] - 1}], (left, numbers)
            shown = await same_page(client, service, {"query": "quay closes six late", "options": facts})
            assert shown["hits"] and not any(hit["unit_ref"].endswith("#closes") for hit in shown["hits"]), shown
            with closing(sqlite3.connect(connection.store_path(service.root), timeout=30)) as store, store:
                store.execute("DELETE FROM store_unit_aliases WHERE unit_id = 'earlier'")
                store.execute("DELETE FROM store_unit_ids WHERE id = 'earlier'")

            # More categories than one request counts: the most used ones, and at one number the first by name.
            many = {f"{FOLDER}/Many {part}.md": f"---\nexomem_id: 00000000-0000-4000-8000-00000000007{part}\n---\n\n# Many {part}\n\n" + "".join(
                f"- [cargo {name:02d}] Load {name}\n" * (1 + name % 2) for name in range(part * 30, part * 30 + 30)) for part in range(3)}
            for path, text in many.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(many))
            for args in ({}, {"types": ["pattern"]}):
                reply, _ = await count(args, {})
                assert reply["categories_beyond_pool"] > 20, reply
            reply, _ = await count({"types": ["nowhere"]}, {})
            assert reply["user_summary"].startswith("None of the most used categories"), reply

            for args, options in (
                ({"query": "quay"}, {}), ({"query": "quay"}, {"result_level": "passage"}), ({"more": "ul1.invented"}, {}), ({"more": ""}, facts),
                ({}, {"categories": [f"cargo {name}" for name in range(65)]}), ({}, {"categories": ["", " "]}), ({}, {"categories": ["fact", "7"]}),
                ({}, {**facts, "widen_categories": True}), ({"query": "quay"}, {"widen_categories": True}),
                ({}, {"list_categories": False, "widen_categories": True, "categories": []}),
                ({}, {**facts, "widen_categories": True, "result_level": "passage"}),
            ):
                await refused_alike(client, service, {**args, "options": {"list_categories": True, **options}})
            for args, options in (
                ({}, {"result_level": "page"}), ({"detail": "full"}, {}), ({"limit": 0}, {}), ({}, {"kinds": []}), ({}, {"people": ["Ada"]}),
                ({}, {"list_categories": 1}), ({}, {"categories": "fact"}), ({"filters": {"unit.kind": "decision"}}, {}),
            ):
                await refused(service, {**args, "options": {"list_categories": True, **options}})
            await same_page(client, service, {"options": {"list_categories": False, "widen_categories": True, **facts}})

            # Another name of a category that holds for one project only means it on the pages of that project, which the
            # engine does not know. Its own name means the same everywhere.
            await asyncio.to_thread(save, service.root, f"{SCHEMA}/semantic-language-registry.yaml", OVERLAY)
            yard = {f"{FOLDER}/{name} log.md": f"---\nexomem_id: 00000000-0000-4000-8000-0000000000{number}\n{project}---\n\n"
                    f"# {name} log\n\n- [yard rule] A rule\n" for name, number, project in (("Yard", 92, "project: yard\n"), ("Lane", 93, ""))}
            for path, text in yard.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(yard))
            await count({}, {})
            ruled, _ = await count({}, {"categories": ["yard rule"]})
            assert ruled["categories_in_use"] == [{"category": "yard_rule", "count": 2}], ruled
            law = f"{FOLDER}/Law log.md"
            await asyncio.to_thread(save, service.root, law, "---\nexomem_id: 00000000-0000-4000-8000-000000000094\nproject: yard\n---\n\n# Law log\n\n- [yard law] A rule\n")
            await settled(service.root, [law])
            await refused(service, {"options": {"list_categories": True}}, "page_unported")
            await count({}, {"categories": ["signal"]})

    asyncio.run(scenario())


@pytest.mark.parametrize("gated", (False, True))
def test_every_page_of_a_list_of_units_has_pythons_bytes(service, monkeypatch, gated):
    """Catches a unit that a list loses, repeats or shows with another page's facts, a total that counts another thing than
    Python's, and a list that is served although Python says more of it, or keeps some of it back."""

    async def scenario():
        async with serving() as client:
            await asyncio.to_thread(save, service.root, f"{SCHEMA}/semantic-language-registry.yaml", OVERLAY)
            await call(client, "create_note", {  # the first write of the service, which also makes the index of waiting pages
                "title": "Quay watch", "type": "insight", "unlinked_reason": "standalone",
                "content": "Quay watch.\n\n## Observations\n- [fact] A watch was kept"})
            pages = unit_pages() | {
                f"{FOLDER}/Berth log.md": "---\nexomem_id: 00000000-0000-4000-8000-000000000088\nproject: yard\nupdated: 2025-03-01\n---\n\n"
                "# Berth log\n\n- [fact] The quay of the yard\n- [fact] An \u00e9t\u00e9 in the yard\n- [risk] A loose plank\n"}
            for path, text in pages.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, [path for path in pages if path.startswith("Knowledge Base/")])
            if gated:
                # Units of the page in the trash may not come back, also not as the name in a link of another unit.
                await gate(client, service.root, f"{FOLDER}/Gone log.md", "# Gone log\n\n- [fact] A gone quay\n- [signal] A gone lamp\n")
                linked = f"{FOLDER}/Link log.md"
                await asyncio.to_thread(save, service.root, linked, "---\nupdated: 2025-03-05\n---\n\n# Link log\n\n"
                                        "- [fact] The quay of [[Gone log]] and [[Moon log]]\n- [decision] A quay without a link\n")
                await settled(service.root, [linked])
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
                {"limit": 2, "tags": [], "options": {"categories": ["fact"], "mode": "keyword", "result_level": "unit"}},
                {"limit": 2, "types": ["insight"], "options": {"categories": ["fact"], "mode": "hybrid"}},
                {"limit": 3, "filters": {"page.status": {"$ne": "superseded"}}, "options": {"categories": ["fact"]}},
                {"limit": 2, "query": "a", "options": {"kinds": ["observation", "decision"], "mode": "keyword"}},
                {"query": "gannet", "options": {"kinds": ["observation"], "mode": "keyword"}},
                {"limit": 3, "query": "quay", "options": {"result_level": "unit"}},
                {"limit": 10, "query": "Lamp lit", "options": {"result_level": "unit"}},
                {"limit": 4, "query": "rule fact quay", "types": ["insight"], "options": {"result_level": "unit"}},
                {"query": "gannet", "options": {"result_level": "unit"}},
                # Words within a category or a kind rank every unit of it, whatever the pages of the others hold.
                {"limit": 2, "query": "quay", "options": {"categories": ["fact"]}},
                {"limit": 3, "query": "rule of the log", "options": {"categories": ["quay rule", "decision", "fact"], "rerank": False}},
                {"limit": 4, "query": "a mooring at the quay", "options": {"kinds": ["berths", "observation", "decision"]}},
                {"limit": 1, "query": "old rule", "types": ["insight"], "options": {"categories": ["fact"]}},
                {"query": "sent decision", "options": {"kinds": ["decision"]}},
                {"query": "gannet", "options": {"categories": ["fact"]}}, {"query": "a", "options": {"kinds": ["slipway"]}},
                {"limit": 1, "query": "quay", "filters": {"page.status": {"$ne": "active"}}, "options": {"categories": ["fact"]}},
                # The store folds no letter but those of ASCII, so a list by such words holds them as they stand.
                {"query": "\u00e9t\u00e9 \u201cquay\u201d", "options": {"categories": ["fact"]}},
                {"query": "\u00c9T\u00c9 QUAY", "options": {"result_level": "unit"}},
                *({"query": word, "options": {"kinds": ["observation"], "mode": "keyword"}} for word in (
                    "\u00c9T\u00c9", "\u201cQUAY\u201d", "\u0160ILMA", "\u0161ilma")),
                # Beside words the reply counts the units that belong to no project.
                *({"limit": limit, "query": query, "projects": ["yard"], "options": {"categories": ["fact"], **mode}} for limit, query, mode in (
                    (1, "quay", {"mode": "keyword"}), (100, "quay", {"mode": "keyword"}), (100, "\u00c9T\u00c9", {"mode": "keyword"}),
                    (100, "\u00c9T\u00c9 quay", {}), (100, "gannet", {"mode": "keyword"}))),
            ):
                walks[json.dumps(shape)] = await every_page(client, service, shape)
            # While the release gate acts, the pages after the first come from more units than such a ranking keeps.
            with pool_of(4, monkeypatch):
                for options in ({"categories": ["signal"]}, {"result_level": "unit"}):
                    *_, last = await every_page(client, service, {"limit": 2, "query": "lamp", "options": options})
                    assert last["offset"] == (6 if gated else 2) and last["more_may_match"], last
            everything = [hit for page in walks[json.dumps({"limit": 1, "options": {"categories": ["fact"]}})] for hit in page["hits"]]
            assert len({hit["unit_ref"] for hit in everything}) == len(everything) > 9, everything
            assert {hit["parent_title"] for hit in everything} >= {"Tide log", "Moon log", "Old log", "Undated log"}
            assert any(hit.get("verdict") == "confirmed" for hit in everything), "control: a unit has a verdict"
            assert any(hit.get("categories") for hit in everything), "control: a unit has two categories"
            assert any("[[" in hit["excerpt"] for hit in everything), "control: a unit has a link"
            assert any(len(hit["excerpt"]) == 320 for hit in everything), "control: a unit is cut"

            literal = [hit for page in walks[json.dumps({"limit": 2, "query": "a", "options": {
                "kinds": ["observation", "decision"], "mode": "keyword"}})] for hit in page["hits"]]
            assert [hit["parent_title"] for hit in literal[-2:]] == ["Old log"] * 2, "control: a replaced page comes last"

            within = [hit for shape, pages in walks.items() if "query" in (asked := json.loads(shape)) and asked["query"].strip()
                      and asked["options"].keys() & {"categories", "kinds"} and "mode" not in asked["options"]
                      for page in pages for hit in page["hits"]]
            assert any("[[" in hit["excerpt"] for hit in within), "control: a ranked unit has a link"
            assert any("\u00e9" in hit["excerpt"] for hit in within), "control: a word outside ASCII"
            assert {hit["parent_title"] for hit in within} >= {"Tide log", "Moon log", "Old log"}, "control: a replaced page"
            assert not any("sent" in hit["excerpt"] for hit in within), "control: a unit is kept out of the ranking"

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
                if "query" not in args:
                    await refused_alike(client, service, args)
            for args in (
                {**facts, "detail": "full"}, {**facts, "deep": True},
                {**facts, "filters": {"unit.kind": "decision"}}, {**facts, "limit": 0}, {**facts, "limit": 2.0},
                *({"options": {"categories": ["fact"], **options}} for options in (
                    {"mode": "graph"}, {"result_level": "page"}, {"relations": ["supports"]},
                    {"people": ["Ada"]}, {"scope": "yard"})),
                *({"options": {"categories": categories}} for categories in (
                    ["fact"] * 65, ["fact", 1], ["1 fact"], [""], ["x" * 65], "fact", ["yard law"],
                    # Python checks a label again after its NFKC form and case fold.
                    ["\u0130x"], ["\u0140"], ["a\uff9e"], ["\u00df" * 33])),
                # Python refuses a null under a name that it does not know, and under `temporal` for its type.
                {**facts, "nope": None}, {"options": {"categories": ["fact"], "nope": None}},
                {"options": {"categories": ["fact"], "temporal": None}}, {"options": {"categories": ["fact"], "scope": None}},
                # A forged place past any list: Python counts on, the engine would leave an i64.
                {**facts, "more": unit_listing.encode(dataclasses.replace(
                    unit_listing.decode(more, request), position=2**63 - 5), request)},
            ):
                await refused(service, args)
            # An empty list asks for nothing, alone or beside a full one, and a list without words has nothing to demote.
            for options in ({"categories": []}, {"categories": ["fact"], "kinds": []}, {"categories": ["fact"], "prefer_active": False}):
                assert (await same_page(client, service, {"options": options}))["hits"], options
            # No unit is of a picture, and a list of nothing says so in Python's words.
            for args in ({**facts, "file_types": ["image"]}, {"options": {"categories": ["fact"], "file_types": ["image"]}}):
                assert (await same_page(client, service, args))["hits"] == [], args
            # Python counts as many units of no project as such a limit asks for, and the engine at most a hundred.
            await refused(service, {**facts, "limit": 101, "query": "quay", "projects": ["yard"], "options": {
                "categories": ["fact"], "mode": "keyword"}})
            # The store keeps no bytes of a page outside the managed folder, so no record can name its revision.
            for query in ("", "quay"):
                await refused(service, {"query": query, "options": {"categories": ["fact"], "scope": "vault"}}, "page_unported")
            # A list this short names the categories near its own.
            for args in ({"options": {"categories": ["harbour_rule"]}}, {"options": {"categories": ["yard rule"]}}, {**facts, "projects": ["yard"]}):
                assert (await same_page(client, service, args))["near_categories"], args

            # Python finds a unit again by its line counted by "\n" alone, so it drops each unit of a page that breaks a
            # line otherwise; two copies of a page under one id give their units one reference, of which it keeps one.
            odd = {f"{FOLDER}/Odd line {name}.md": f"---\nexomem_id: 00000000-0000-4000-8000-00000000009{number}\n---\n\n"
                   f"# Odd line {name}\n\nText{mark}here.\n\n" + "".join(f"- [{name}] line {line}\n" for line in range(4))
                   for number, (name, mark) in enumerate((("public0", "\u2028"), ("public1", " ")), start=3)}
            odd |= {f"{FOLDER}/Twin day {name}.md": "---\nexomem_id: 00000000-0000-4000-8000-000000000095\n"
                    f"updated: {updated}\n---\n\n# Twin day {name}\n\n- [twin day] same ^one\n- [twin day] other ^two\n"
                    for name, updated in (("A", "2025-07-01"), ("B", "2025-06-01"))}
            # The list names one of two pages with one id, and the door could not tell which.
            odd[f"{FOLDER}/Twin day A.md"] += "".join(f"- [lone day] line {line}\n" for line in range(4))
            for path, text in odd.items():
                await asyncio.to_thread(save, service.root, path, text)
            await settled(service.root, list(odd))
            for categories in (["public0"], ["twin day"], ["lone day"]):
                for query in ("", "same line"):
                    args = {"limit": 50, "query": query, "options": {"categories": categories}}
                    await refused(service, args, "page_unported")
                    assert "error" not in await python_search(client, args)
            await same_page(client, service, {"limit": 50, "options": {"categories": ["public1"]}})
            # Such a page counts for the ranking, and only a hit of it is Python's to show.
            mixed = {"limit": 1, "options": {"categories": ["public0", "lone day", "signal"]}}
            [hit] = (await same_page(client, service, {**mixed, "query": "Lamp 7 was lit"}))["hits"]
            assert hit["excerpt"] == "Lamp 7 was lit"
            await refused(service, {**mixed, "query": "line 1"}, "page_unported")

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

            # Another name of a project's own category is read by the page's project, which the engine does not know.
            yard = f"{FOLDER}/Yard log.md"
            for label in ("yard rule", "yard law"):
                await asyncio.to_thread(save, service.root, yard, "---\nexomem_id: 00000000-0000-4000-8000-000000000092\nproject: yard\n---\n\n"
                                        f"# Yard log\n\n- [fact, {label}] A rule\n")
                await settled(service.root, [yard])
                if label == "yard rule":
                    await same_page(client, service, {"options": {"categories": ["fact"]}})
                    await same_page(client, service, {"query": "a rule", "options": {"categories": ["fact"]}})
            for query in ("", "a rule"):
                await refused(service, {"query": query, "options": {"categories": ["fact"]}}, "page_unported")
            await same_page(client, service, {"options": {"categories": ["signal"]}})
            await same_page(client, service, {"query": "Lamp 7", "limit": 1, "options": {"categories": ["signal", "fact"]}})

            # A page without an id of its own goes by its path, and so do its units.
            plain = f"{FOLDER}/Plain log.md"
            await asyncio.to_thread(save, service.root, plain, "# Plain log\n\n" + "".join(
                f"- [plain day] No id {line}{' ^named' if line == 2 else ''}\n" for line in range(4)))
            await settled(service.root, [plain])
            for query in ("", "no id 2"):
                page = await same_page(client, service, {"query": query, "options": {"categories": ["plain day"]}})
                assert len({hit["unit_ref"] for hit in page["hits"]}) == 4, page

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
            for query in ("", "lamp"):
                await refused(service, {"query": query, "options": {"categories": ["signal"]}})

            # A rule may keep a folder's pages from their owner too, so the engine stays out of the whole vault.
            for folder, text in GOVERNED.items():
                file = policy.governance_root(service.root) / folder / "owner.yaml"
                file.parent.mkdir(parents=True, exist_ok=True)
                file.write_text(text, encoding="utf-8")
            await refused(service, {"options": {"categories": ["signal"]}}, "governance")

    asyncio.run(scenario())
