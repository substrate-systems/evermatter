"""A store's counts and category names cover only the pages that the policy releases to the owner.

The store releases every page to the owner, also under a policy that does not compile or a rule that names the
owner, so the policy itself decides what a count may cover. No later check of a hit corrects a count.
"""

from __future__ import annotations

import json

import pytest
from test_closed_folder_category_counts import OPEN, page
from test_governance_egress import write_broken_policy, write_rule, write_scope
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_served import call, commit, store_thread

from evermatter import find
from evermatter.governance import egress
from evermatter.vault_store import write

#: `write_scope` selects this folder.
WITHHELD = "Knowledge Base/Notes/Patterns/harbour.md"
SECRET = "tidefacts"


def owner_rule(vault):  # noqa: F811
    write_scope(vault)
    write_rule(vault, ceiling=egress.LEVEL_NONE, audience="owner")


@pytest.mark.timeout(300)
@pytest.mark.parametrize("cached", [False, True], ids=["first search", "repeated search"])
@pytest.mark.parametrize(("restrict", "left"), [(write_broken_policy, 0), (owner_rule, 1)], ids=["broken", "owner rule"])
def test_a_stores_counts_and_category_names_follow_the_policy(restrict, left, cached, stored):  # noqa: F811
    def ask(**arguments):
        return call(stored, "ask_memory", result_level="unit", **arguments)

    def told():
        return {
            "list": ask(query="", list_categories=True),
            "exact": ask(query="", categories=["tidefact"], limit=5),
            "widened": ask(query="", categories=["tidefact"], limit=5, widen_categories=True),
            "words": ask(query="words", categories=["tidefact"], limit=5, mode="keyword"),
        }

    with store_thread(stored):
        commit(stored, puts=(
            write.PagePut(WITHHELD, page("Harbour", 1, "2026-02-01", "- [tidefact] Tide words. ^a1", f"- [{SECRET}] Pier words. ^a2")),
            write.PagePut(OPEN, page("Lantern", 2, "2026-01-01", "- [tidefact] Lantern words. ^l1")),
        ))
        if cached:
            before = told()
            assert SECRET in json.dumps(before["list"]) and SECRET in json.dumps(before["words"])
            assert before["exact"]["total"] == 2
        restrict(stored)
        if not cached:
            find.clear_cache()

        after = told()

        assert SECRET not in json.dumps(after)
        for name in ("exact", "widened", "words"):
            assert (after[name]["total"], len(after[name]["hits"])) == (left, left), name
        counted = {entry["category"]: entry["count"] for entry in after["list"]["categories_in_use"]}
        assert counted.get("tidefact", 0) == left


@pytest.mark.timeout(300)
def test_an_owner_whom_no_rule_names_pays_no_decision_for_each_page(stored, monkeypatch):  # noqa: F811
    with store_thread(stored):
        commit(stored, puts=(write.PagePut(OPEN, page("Lantern", 2, "2026-01-01", "- [tidefact] Lantern words. ^l1")),))
        write_scope(stored)
        write_rule(stored, ceiling=egress.LEVEL_NONE)
        real, answers = egress.counted_pages, []
        monkeypatch.setattr(egress, "counted_pages", lambda *a: answers.append(real(*a)) or answers[-1])

        reply = call(stored, "ask_memory", result_level="unit", query="", list_categories=True)

        assert "tidefact (1)" in reply["user_summary"]
        assert answers and set(answers) == {None}
