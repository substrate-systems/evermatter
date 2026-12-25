"""Page through ranked searches with Python and with the built read engine, and compare each page.

Python is the oracle: a page must have the same bytes from both, its `more` value included, and leave the same row in the
log. A request that the engine does not continue must be refused, because Python words each such error.

Run it as ``test_search_parity.py``: ``PYTHONPATH=tests pytest -p conftest native/test_search_paging_parity.py``.
"""

from __future__ import annotations

import asyncio
import json
import sys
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
    find,
    ranked_paging,
    read_engine_client,
    read_engine_search_state,
    semantic_contract,
)
from evermatter.collection_store import capability  # noqa: E402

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
    **dict.fromkeys((
        "search-unit-list-first-page", "search-unit-list-continued-page", "search-unit-list-changed",
        "search-unit-list-continuation-not-minted", "search-unit-list-whole", "search-unit-list-changed-last-page",
        "search-unit-list-empty", "search-unit-list-whole-without-near", "search-unit-list-first-page-total-not-exact",
        "search-unit-list-continued-empty"), UNITS),
    **dict.fromkeys((
        "search-near-categories", "search-near-categories-tie-first", "search-near-categories-not-counted",
        "search-list-categories", "search-list-categories-named", "search-list-categories-invalid-category",
        "search-list-categories-with-query", "search-list-categories-with-more", "search-list-categories-not-countable",
        "search-list-categories-none-in-use", "search-list-categories-no-category-name", "search-list-categories-too-many",
    ), "the count of the categories is not ported"),
    **dict.fromkeys((
        "search-widened-tiers", "search-widen-with-list-categories", "search-widened-first-page-cut",
        "search-widened-related-page", "search-widened-ranked-by-text", "search-widened-page-search",
        "search-widened-keyword-no-match", "search-widened-keyword-query", "search-widen-without-categories",
        "search-widen-passage", "search-widened-relation-check", "search-widened-dimension-check",
        "search-widened-no-complete-list"), "a search widened by category ties is not ported"),
}

FOLDER = "Knowledge Base/Notes/Insights"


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
    same_search(oracle, served, row, shape or json.dumps(args))
    assert json.dumps(served.reply) == json.dumps(oracle), shape or args
    return oracle


async def refused(service, args: dict, **search) -> None:
    served = await asyncio.to_thread(engine_search, service.engine, service.root, args, **search)
    assert (served.status, served.reason, served.reply) == ("not_served", "args_unported", None), args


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
