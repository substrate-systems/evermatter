"""Searches of a request that takes no waiting pages into account (OpenSpec change
`keep-recall-available-during-pending-recovery`).

A store-mode vault has no waiting pages, and an offline caller goes on when they cannot be read. Both requests
then hold an empty overlay in place of the real one, so a member that only the real one has breaks their searches.
Every pull request runs this module (`tests/pr_guard_modules.txt`), so it holds one vault per request and no more.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_embeddings import catch_up
from test_vault_store_embeddings import encoder as encoder  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401

from evermatter import epistemic_graph, find, freshness, pending_recall
from evermatter.vault_store import write

KEEPER = "Knowledge Base/Notes/Keeper.md"
SURVEY = "Knowledge Base/Notes/Survey.md"
PAGES = {
    KEEPER: (
        "---\ntitle: Keeper\ntype: insight\nupdated: 2026-03-01\n---\n# Keeper\n\nThe keeper reads the gauge.\n\n"
        "## Claim\n- id: lamp\n- relations: derived_from: [[Survey]]\n\nThe zetalamp burns oil.\n\n"
        "## Relations\n\n- supports [[Survey]]\n"
    ),
    SURVEY: (
        "---\ntitle: Survey\ntype: insight\nupdated: 2026-03-01\n---\n# Survey\n\nThe casks were counted.\n"
    ),
}
UNITS = {"query": "zetalamp", "result_level": "unit"}
#: Each search that reads the waiting pages in its own place, with the pages that it finds.
SEARCHES = {
    "a relation": ({"query": "", "mode": "keyword", "relations": ["supports"]}, {KEEPER, SURVEY}),
    "the relations of a page": ({"query": "", "mode": "keyword", "relation_of": SURVEY}, {KEEPER}),
    "units by dimension": (
        {**UNITS, "mode": "keyword", "filters": {"unit.dimension": {"$eq": "provenance"}}}, {KEEPER},
    ),
    "units by word and meaning": ({**UNITS, "mode": "hybrid"}, {KEEPER}),
    "pages by word and meaning": ({"query": "zetalamp", "mode": "hybrid"}, {KEEPER}),
}


def _answers(root) -> dict[str, set[str] | str]:
    answers: dict[str, set[str] | str] = {}
    for name, (options, _expected) in SEARCHES.items():
        find.clear_cache()
        try:
            hits = find.find(root, scope="kb-only", limit=5, released_out=set(), **options)
        except Exception as error:  # noqa: BLE001 - one broken search must not hide the others
            answers[name] = f"{type(error).__name__}: {error}"
        else:
            # A search by meaning may add pages that do not hold the word.
            found = {getattr(hit, "parent_path", None) or hit.path for hit in hits}
            answers[name] = found & {KEEPER} if options["mode"] == "hybrid" else found
    return answers


EXPECTED = {name: expected for name, (_options, expected) in SEARCHES.items()}


def test_a_store_mode_vault_answers_every_kind_of_search(stored, writer, encoder):  # noqa: F811
    write.commit(writer, write.StoreChange(
        write.Origin.GOVERNED, "test",
        puts=tuple(write.PagePut(rel, text.encode()) for rel, text in PAGES.items()),
    ))
    catch_up(stored)

    assert _answers(stored) == EXPECTED
    coverage = find._request_pending_coverage(stored, managed=True, timings=None)
    assert type(coverage) is pending_recall.PendingOverlay and coverage.ready and not coverage.waiting


def test_an_offline_caller_answers_every_kind_of_search_when_custody_is_unreadable(
    tmp_path, monkeypatch: pytest.MonkeyPatch
):
    for rel, text in PAGES.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, encoding="utf-8")
    epistemic_graph.EpistemicGraphIndex(tmp_path).rebuild_all()
    unreadable = replace(pending_recall.overlay(tmp_path), outcome="warming", failure_code="custody_unreadable")
    assert not unreadable.servable
    monkeypatch.setattr(freshness, "recall_pending_coverage", lambda _root: unreadable)

    assert _answers(tmp_path) == EXPECTED
    degraded: list[str] = []
    assert find.find(tmp_path, query="zetalamp", mode="keyword", degraded_out=degraded)
    assert find._PENDING_VISIBILITY_COMPONENT in degraded, "the reply says that saved pages may be missing"
