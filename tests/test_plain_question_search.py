"""Keyword search answers a plain question, and leads from a superseded page to its current successor."""

from __future__ import annotations

import pytest
from test_derived_identifier_egress import _call
from test_find_release_borrowed import EXTERNAL, RULE_ID, SCOPE_ID, _drop_caches
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import build_indexes, migrate_apply, vault  # noqa: F401

from evermatter import commands
from evermatter.governance.principal import RequestPrincipal, owner_principal, request_scope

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


def test_a_plain_question_finds_the_page_that_answers_it_first(post) -> None:
    """The newer page with the question's common words must not win, and the answer names BM25 as its lane."""
    hits = _answer(post, QUESTION, limit=5, explain=True)

    assert hits[0]["path"] == COURIER
    assert list(hits[0]["ranking_explanation"]["lanes"]) == ["bm25"]


def test_a_literal_lookup_keeps_its_matches_and_their_order(post) -> None:
    """An identifier, a quoted phrase and words that a page holds never widen to pages that match in part."""
    assert _paths(post, "LK-2041", limit=10) == [f"{NOTES}/Claim B.md", f"{NOTES}/Claim A.md"]
    assert _paths(post, "claim LK-2041", limit=10) == [f"{NOTES}/Claim B.md", f"{NOTES}/Claim A.md"]
    assert _paths(post, "LK-9999", limit=10) == []
    assert _paths(post, '"larkline tariff"', limit=10) == []


def test_a_superseded_page_yields_its_successor_within_a_limit_of_one(post) -> None:
    """The successor does not hold the query's words, so only the old page's link can bring it in."""
    assert _paths(post, "pallet tariff", limit=1) == [NEW_RATE]
    assert _paths(post, "pallet tariff", limit=5) == [NEW_RATE, OLD_RATE]
    assert _paths(post, "pallet tariff", limit=1, prefer_active=False) == [OLD_RATE]


def test_a_page_the_caller_may_not_see_neither_answers_nor_holds_an_answer_back(post) -> None:
    """A withheld successor leaves the old page alone, with no name of it, and a withheld literal match
    does not stop the question's answer."""
    assert _paths(post, "depot noon", limit=1) == [PRIVATE_DEPOT]
    assert _paths(post, "depot noon", EXTERNAL, limit=5) == [OLD_DEPOT]
    served = str(_call(post, EXTERNAL, "ask_memory", query="depot noon", mode="keyword", limit=5))
    assert OLD_DEPOT in served
    assert PRIVATE not in served

    assert _paths(post, ASKED_BEFORE, limit=5) == [PRIVATE_QUESTION]
    assert _paths(post, ASKED_BEFORE, EXTERNAL, limit=1) == [PRINTER]
