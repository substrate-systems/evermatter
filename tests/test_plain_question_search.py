"""Keyword search answers a plain question, and leads from a superseded page to its current successor."""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest
from _public_call import public_call
from fastmcp import Client
from test_find_release_borrowed import EXTERNAL, RULE_ID, SCOPE_ID, _drop_caches
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401

from evermatter import commands, find, lexstore, server
from evermatter import vault as vault_module
from evermatter.collection_store import connection
from evermatter.governance import principal
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope
from evermatter.ranking_config import DEFAULT_RANKING

OWNER = owner_principal()
NOTES = "Knowledge Base/Notes/Post"
PRIVATE = f"{NOTES}/Private"
QUESTION = "Which courier do we use for parcels abroad?"
ASKED_BEFORE = "What labels does the blue printer take?"

COURIER = f"{NOTES}/Shipping.md"
PRINTER = f"{NOTES}/Printer.md"
OLD_RATE = f"{NOTES}/Pallet rate 2024.md"
NEW_RATE = f"{NOTES}/Pallet rate 2025.md"
OLD_DEPOT = f"{NOTES}/Depot hours.md"
PRIVATE_DEPOT = f"{PRIVATE}/Depot hours next.md"
PRIVATE_QUESTION = f"{PRIVATE}/Question.md"
PRIVATE_LEASE = f"{PRIVATE}/Lease 2024.md"
NEW_LEASE = f"{NOTES}/Lease 2025.md"
SITE_RULES = f"{NOTES}/Site rules.md"
OLD_BADGE = f"{NOTES}/Badge rule.md"
PRIVATE_BADGE = f"{PRIVATE}/Badge rule next.md"
PRIVATE_BADGE_LINK = f"[[{PRIVATE_BADGE[:-3]}]]"
SITE_RULES_LINK = f"[[{SITE_RULES[:-3]}]]"
OLD_KILN = f"{NOTES}/Kiln rota 2024.md"
NEW_KILN = f"{NOTES}/Kiln rota 2025.md"
OLD_SHED = f"{NOTES}/Shed key 2024.md"
NEW_SHED = f"{NOTES}/Shed key 2025.md"
OLD_STRAY = f"{NOTES}/Stray link.md"
DOCK_CLIP = f"{NOTES}/Dock.mp4"
DOCK = f"{DOCK_CLIP}.md"
YARD_CLIP = f"{NOTES}/Yard.mp4"
YARD = f"{YARD_CLIP}.md"
OLD_YARD = f"{NOTES}/Yard rota.md"

PAGES = {
    COURIER: ("updated: 2025-01-01", "Larkline is the courier that takes our parcels to other countries."),
    # It shares only the question's common words, and it is the newer page.
    PRINTER: ("updated: 2025-06-01", "Which printer do we use? We use the blue one for labels, and do so for now."),
    f"{NOTES}/Claim A.md": ("updated: 2025-02-01", "Claim LK-2041 was paid."),
    f"{NOTES}/Claim B.md": ("updated: 2025-03-01", "Claim LK-2041 was filed."),
    f"{NOTES}/Claim C.md": ("updated: 2025-04-01", "Claim LK-2042 was filed."),
    # The old page was touched after its successor, so an order by date alone puts it first.
    OLD_RATE: (
        f'updated: 2025-05-01\nstatus: superseded\nsuperseded_by:\n  - "[[{NEW_RATE[:-3]}]]"',
        "The pallet tariff is ninety.",
    ),
    NEW_RATE: ("updated: 2025-01-15\nstatus: active", "A pallet now costs one hundred and ten."),
    OLD_DEPOT: (
        f'updated: 2025-01-20\nstatus: superseded\nsuperseded_by:\n  - "[[{PRIVATE_DEPOT[:-3]}]]"',
        "The depot closes at noon.",
    ),
    PRIVATE_DEPOT: ("updated: 2025-01-21\nstatus: active", "The depot closes at three."),
    PRIVATE_QUESTION: ("updated: 2025-07-01", f"Someone asked: {ASKED_BEFORE}"),
    PRIVATE_LEASE: (
        f'updated: 2025-01-22\nstatus: superseded\nsuperseded_by:\n  - "[[{NEW_LEASE[:-3]}]]"',
        "The garage lease ends in March.",
    ),
    NEW_LEASE: ("updated: 2025-01-23\nstatus: active", "The garage is now rented by the month."),
    SITE_RULES: ("updated: 2025-01-24", "The landlord checks the fence, the gate and the lamps, and sees each permit."),
    # Two pages replaced it, and `external` may see only the second.
    OLD_BADGE: (
        f'updated: 2025-01-26\nstatus: superseded\nsuperseded_by:\n  - "{PRIVATE_BADGE_LINK}"\n  - "{SITE_RULES_LINK}"'
        f'\nsources:\n  - "{PRIVATE_BADGE_LINK}"\n  - "{SITE_RULES_LINK}"',
        "- [site access] Visitors wear a yellow badge. ^badge",
    ),
    PRIVATE_BADGE: ("updated: 2025-01-27\nstatus: active", "Guests sign the book at the desk."),
    # Obsidian writes this link when the managed folder is opened as its own vault.
    OLD_KILN: (
        f'updated: 2025-01-28\nstatus: superseded\nsuperseded_by:\n  - "[[{NEW_KILN[len("Knowledge Base/"):-3]}]]"',
        "The glazing rota starts on Monday.",
    ),
    NEW_KILN: ("updated: 2025-01-29\nstatus: active", "Firing now begins midweek."),
    # The link text that a writer or a link repair leaves when the name is unique: the page's name alone.
    OLD_SHED: (
        f'updated: 2025-01-29\nstatus: superseded\nsuperseded_by:\n  - "[[{NEW_SHED.rsplit("/", 1)[-1][:-3]}]]"',
        "The shed key hangs by the door.",
    ),
    NEW_SHED: ("updated: 2025-01-30\nstatus: active", "The office keeps it now."),
    OLD_STRAY: (
        'updated: 2025-01-30\nstatus: superseded\nsuperseded_by:\n  - "[[../outside]]"', "The awning folds at dusk.",
    ),
    # `external` may see the video's page and not its frame.
    DOCK: (f"updated: 2025-01-31\nmedia_file: {DOCK_CLIP}", "A walrus on the dock."),
    f"{PRIVATE}/dock-frame.jpg.md": (
        f"updated: 2025-01-31\nparent_media: {DOCK_CLIP}\nmedia_file: {PRIVATE}/dock-frame.jpg\nframe_ts: 1.0",
        "zebra walrus",
    ),
    # `external` may see the replacing video's page and not the frame that holds the question's words. The old
    # page was touched last, so it leads and brings its successor in.
    OLD_YARD: (
        f'updated: 2025-02-04\nstatus: superseded\nsuperseded_by:\n  - "[[{YARD[:-3]}]]"', "The heron crossing rota.",
    ),
    YARD: (f"updated: 2025-02-03\nstatus: active\nmedia_file: {YARD_CLIP}", "A clip about the yard."),
    f"{PRIVATE}/yard-frame.jpg.md": (
        f"updated: 2025-02-03\nparent_media: {YARD_CLIP}\nmedia_file: {PRIVATE}/yard-frame.jpg\nframe_ts: 1.0",
        "heron crossing",
    ),
    # Each is a better match for the forklift question than the site rules are.
    **{
        f"{PRIVATE}/Forklift {number}.md": ("updated: 2025-01-25", "The forklift permit lapses soon.")
        for number in range(3)
    },
}


@pytest.fixture(params=[False, True], ids=["file-mode", "store-mode"])
def post(vault, request):  # noqa: F811
    for rel, (frontmatter, body) in PAGES.items():
        (vault / rel).parent.mkdir(parents=True, exist_ok=True)
        title = rel.rsplit("/", 1)[-1][:-3]
        (vault / rel).write_text(f"---\ntitle: {title}\ntype: note\n{frontmatter}\n---\n# {title}\n\n{body}\n")
    for folder, name, text in (
        ("scopes", "private", f'id: {SCOPE_ID}\nname: Private\npaths: ["Notes/Post/Private/**"]\n'),
        ("rules", "private-external", f'id: {RULE_ID}\nscope_ids: ["{SCOPE_ID}"]\naudience: external\nceiling: 0\n'),
    ):
        path = vault / "Knowledge Base" / "_Governance" / folder / f"{name}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"governance_version: 1\n{text}")
    build_indexes(vault)
    if request.param:
        assert migrate_apply(vault) == 0
    _drop_caches()
    return vault


def _answer(root, query: str, who: RequestPrincipal = OWNER, **find_args):
    with request_scope(who):
        answer = commands.op_find(root, query=query, mode="keyword", **find_args)
    return answer["hits"] if isinstance(answer, dict) else answer


def _paths(root, query: str, who: RequestPrincipal = OWNER, **find_args) -> list[str]:
    return [hit["path"] for hit in _answer(root, query, who, **find_args)]


def _matches(root, query: str, who: RequestPrincipal = OWNER, **find_args) -> list[tuple[str, dict | None]]:
    return [(hit["path"], hit.get("match")) for hit in _answer(root, query, who, **find_args)]


def _answer_over_mcp(monkeypatch, who: RequestPrincipal, query: str, **arguments) -> dict | list[dict]:
    """What an MCP client bound to `who` receives from `search_memory`."""
    monkeypatch.setattr(server, "load_dotenv", lambda *args, **kwargs: None)
    # A caller without an issuer gets no authorization session from the MCP stack.
    caller = replace(who, issuer_family="example-issuer")
    monkeypatch.setattr(principal, "resolve_mcp_principal", lambda: caller)
    mcp = server.build_server(require_auth=False)

    async def call():
        async with Client(mcp) as client:
            return await client.call_tool(
                *public_call("ask_memory", {"query": query, "mode": "keyword", "detail": "full", **arguments})
            )

    payload = asyncio.run(call()).structured_content
    return payload.get("result", payload)


def _over_mcp(monkeypatch, who: RequestPrincipal, query: str, **arguments) -> list[dict]:
    """The hits of that answer."""
    answer = _answer_over_mcp(monkeypatch, who, query, **arguments)
    return answer["hits"] if isinstance(answer, dict) else answer


def test_a_plain_question_finds_the_page_that_answers_it_first(post) -> None:
    """The newer page with the question's common words must not win, and a page that holds only some of the
    words says so in both hit shapes."""
    hits = _answer(post, QUESTION, limit=5, explain=True)

    assert hits[0]["path"] == COURIER
    assert list(hits[0]["ranking_explanation"]["lanes"]) == ["bm25"]
    assert hits[0]["match"] == {"kind": "partial"}
    assert _matches(post, QUESTION, limit=1, detail="compact") == [(COURIER, {"kind": "partial"})]


def test_a_literal_lookup_keeps_its_matches_and_their_order(post) -> None:
    """An identifier, a quoted phrase and words that a page holds never widen to pages that match in part."""
    claims = [(f"{NOTES}/Claim B.md", None), (f"{NOTES}/Claim A.md", None)]
    assert _matches(post, "LK-2041", limit=10) == claims
    assert _matches(post, "claim LK-2041", limit=10) == claims
    assert _matches(post, '"claim LK-2041"', limit=10) == claims
    assert _paths(post, "LK-9999", limit=10) == []
    # One page holds both words, in the other order.
    assert _paths(post, '"tariff pallet"', limit=10) == []


def test_a_superseded_page_yields_its_successor_within_a_limit_of_one(post) -> None:
    """The successor does not hold the query's words, so only the old page's link can bring it in, and the
    hit names that page."""
    successor = (NEW_RATE, {"kind": "successor", "of": OLD_RATE})
    assert _matches(post, "pallet tariff", limit=1, detail="compact") == [successor]
    assert _matches(post, "pallet tariff", limit=5) == [successor, (OLD_RATE, None)]
    assert _paths(post, "pallet tariff", limit=1, prefer_active=False) == [OLD_RATE]


def test_an_exact_lookup_leads_only_to_a_successor_that_holds_what_was_asked_for(post) -> None:
    """With room for one page, a successor without the phrase would hide the only page that holds it."""
    assert _matches(post, '"pallet tariff"', limit=1) == [(OLD_RATE, None)]
    assert _matches(post, "tariff", limit=1) == [(OLD_RATE, None)]
    assert _matches(post, "pallet", limit=1) == [(NEW_RATE, None)]


def test_a_page_the_caller_may_not_see_neither_answers_nor_holds_an_answer_back(post) -> None:
    """A withheld successor leaves the old page alone, a withheld literal match does not stop the
    question's answer, and no hit names a withheld page."""
    assert _paths(post, "depot noon", limit=1) == [PRIVATE_DEPOT]
    assert _paths(post, "depot noon", EXTERNAL, limit=5) == [OLD_DEPOT]

    assert _paths(post, ASKED_BEFORE, limit=5) == [PRIVATE_QUESTION]
    assert _paths(post, ASKED_BEFORE, EXTERNAL, limit=1) == [PRINTER]

    assert _matches(post, "garage lease march", limit=1) == [
        (NEW_LEASE, {"kind": "successor", "of": PRIVATE_LEASE})
    ]
    assert _matches(post, "garage lease march", EXTERNAL, limit=5) == [(NEW_LEASE, {"kind": "partial"})]


def test_a_match_in_a_withheld_frame_leaves_no_trace_on_its_video(post) -> None:
    """The video's page came back with no text and no `match`, which told the caller that a hidden frame matched."""
    hits = _answer(post, "zebra walrus", EXTERNAL, limit=5)

    assert [(hit["path"], hit.get("match")) for hit in hits] == [(DOCK, {"kind": "partial"})]
    assert "walrus on the dock" in hits[0]["excerpt"]


def test_a_successor_named_from_the_managed_folder_is_found(post) -> None:
    """In a vault whose managed folder is opened on its own, no superseded page led to its replacement."""
    assert _paths(post, "glazing rota Monday", limit=1) == [NEW_KILN]


@pytest.mark.parametrize("who", [OWNER, EXTERNAL], ids=["owner", "external"])
def test_a_successor_named_by_its_name_alone_is_found(post, who, monkeypatch) -> None:
    """A link repair shortens a successor link to the page's name, and search then lost the successor."""
    # The running service keeps the vault's link resolver resident; the search borrows it.
    monkeypatch.setattr(find, "borrow_query_resolver", lambda root, *_args, **_kwargs: find._get_query_resolver(root))
    assert _paths(post, "shed key hangs door", who, limit=1) == [NEW_SHED]


def test_following_successors_builds_no_link_resolver(post, monkeypatch) -> None:
    """Each superseded hit built or walked for the vault-wide resolver, so a search cost grew with the vault."""
    builds: list[object] = []
    monkeypatch.setattr(vault_module.WikilinkResolver, "__init__", lambda self, *a, **k: builds.append(a))

    assert _paths(post, "pallet tariff", limit=5)[0] == NEW_RATE
    _paths(post, "shed key hangs door", limit=5)  # a link written as a name alone
    assert builds == []


def test_an_added_successor_speaks_for_itself_and_not_for_a_withheld_frame(post) -> None:
    """In file mode the successor came back with the frame's empty trace instead of its own text."""
    hits = {hit["path"]: hit for hit in _answer(post, "heron crossing", EXTERNAL, limit=5)}

    assert hits[YARD]["match"] == {"kind": "successor", "of": OLD_YARD}
    assert "clip about the yard" in hits[YARD]["excerpt"]
    # The owner may see the frame, so the frame's own match stands.
    owner = {hit["path"]: hit for hit in _answer(post, "heron crossing", limit=5)}
    assert "heron crossing" in owner[YARD]["excerpt"]
    assert owner[YARD].get("match") != {"kind": "successor", "of": OLD_YARD}


def test_a_successor_link_that_leaves_the_vault_names_no_page(post) -> None:
    """A link to a real file outside the vault failed a restricted caller's whole search."""
    (post.parent / "outside.md").write_text("---\nstatus: active\n---\n# Outside\n")

    assert _paths(post, "awning folds dusk", EXTERNAL, limit=5) == [OLD_STRAY]
    assert _paths(post, "awning folds dusk", limit=5) == [OLD_STRAY]


def test_withheld_pages_at_the_top_of_the_ranking_do_not_empty_the_answer(post, monkeypatch) -> None:
    """The pages that the caller may not see fill the first ranking, so a single cut would answer nothing."""
    # A first ranking of two pages, where the shipped depth would need a fixture of fifty withheld pages.
    shallow = replace(DEFAULT_RANKING, candidate_multiplier=1, candidate_floor=1)
    monkeypatch.setattr(find, "_active_ranking", lambda: shallow)
    assert _paths(post, "When does the forklift permit lapse?", EXTERNAL, limit=1) == [SITE_RULES]


@pytest.mark.parametrize(
    ("level", "path", "field"), [("page", "path", "superseded_by"), ("unit", "parent_path", "parent_superseded_by")]
)
def test_a_superseded_hit_names_only_a_successor_that_the_caller_may_see(post, monkeypatch, level, path, field) -> None:
    """Neither successor is among the results, so judging the results alone leaves the withheld one's name in the hit."""

    def named(who, query):
        return [(hit[path], hit.get(field)) for hit in _over_mcp(monkeypatch, who, query, result_level=level)]

    assert (OLD_BADGE, [PRIVATE_BADGE_LINK, SITE_RULES_LINK]) in named(OWNER, "yellow badge")
    assert named(EXTERNAL, "yellow badge") == [(OLD_BADGE, [SITE_RULES_LINK])]


@pytest.mark.parametrize("post", [True], ids=["store-mode"], indirect=True)
def test_a_search_of_the_whole_vault_runs_its_full_text_match_once(post, monkeypatch) -> None:
    """If SQLite reads the scope's pages first, it runs the match again for each page, and a large vault runs out
    of time."""
    # Some SQLite versions choose that order for a store on their own. With these statistics every version does.
    with closing(sqlite3.connect(connection.store_path(post))) as store, store:
        store.execute("ANALYZE sqlite_schema")
        store.execute(f"INSERT INTO sqlite_stat1 VALUES ('pages', '{lexstore.BROWSE_INDEX}', '2000000 2 1 1')")
    outer_loops = []
    query = lexstore.LexicalStore._substring_query

    def explained(self, conn, *args):
        sent = []
        conn.set_trace_callback(sent.append)
        found = query(self, conn, *args)
        conn.set_trace_callback(None)
        for sql in (sql for sql in sent if "tri MATCH" in sql):
            plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql)]
            outer_loops.append(next(step for step in plan if step.startswith(("SCAN", "SEARCH"))))
        return found

    monkeypatch.setattr(lexstore.LexicalStore, "_substring_query", explained)

    with request_scope(OWNER):
        found = lexstore.search_substring_result(post, "larkline parcels", scope="vault")

    assert found.value == [COURIER]
    assert outer_loops and all(step.startswith("SCAN tri ") for step in outer_loops), outer_loops


@pytest.mark.parametrize("level", ["page", "unit"])
def test_a_deep_search_names_only_the_provenance_that_the_caller_may_see(post, monkeypatch, level) -> None:
    """The pack copies each page's links from its frontmatter, past the check that the hits went through."""

    def parent(who):
        answer = _answer_over_mcp(monkeypatch, who, "yellow badge", result_level=level, deep=True)
        return answer["pack"]["semantic_units"][OLD_BADGE]["parent"]

    owner, external = parent(OWNER), parent(EXTERNAL)
    assert owner["superseded_by"] == [PRIVATE_BADGE_LINK, SITE_RULES_LINK]
    assert owner["sources"] == [PRIVATE_BADGE_LINK, SITE_RULES_LINK]
    assert external["superseded_by"] == ["[unavailable]", SITE_RULES_LINK]
    assert external["sources"] == ["[unavailable]", SITE_RULES_LINK]
    assert external["title"] == owner["title"]
