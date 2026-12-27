"""A search counts exactly what the same search would return, and pages only over what its reader may see."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
import test_near_categories as near
from test_closed_folder_category_counts import page
from test_governance_egress import write_rule, write_scope
from test_managed_collections_migration import coordinator_url  # noqa: F401
from test_near_categories import _fresh_state, needs_fts5  # noqa: F401
from test_vault_store_migration import vault  # noqa: F401
from test_vault_store_read_write import stored, writer  # noqa: F401
from test_vault_store_served import call, commit, store_thread

from evermatter import cli_ops
from evermatter import find as find_module
from evermatter import unit_listing as ul
from evermatter.governance import egress, lifecycle
from evermatter.vault_store import write

_KB = "Knowledge Base"


def _vault(tmp_path: Path, *lines: str) -> Path:
    vault = near._vault(tmp_path, {})
    for day, line in enumerate(lines, start=1):
        near._page(vault, f"note-{day}", [line], day=day)
    near._refresh(vault)
    return vault


def _listed(vault: Path, **arguments: Any) -> dict[str, int]:
    reply = near._search(vault, query="", list_categories=True, **arguments)
    return {entry["category"]: entry["count"] for entry in reply["categories_in_use"]}


@needs_fts5
def test_the_kind_of_a_statement_is_not_counted_as_its_category(tmp_path: Path) -> None:
    """Catches a count of `observation`, the kind of every plain statement, that takes in all of them."""
    vault = _vault(tmp_path, "- [observation] First. ^aa", "- [goal] Second. ^bb", "- [rule] Third. ^cc")

    assert _listed(vault, categories=["observation"]) == {"observation": 1}
    assert near._search(vault, query="", categories=["observation"])["total"] == 1


@needs_fts5
def test_a_titled_block_counts_under_its_kind_only_without_a_category_of_its_own(tmp_path: Path) -> None:
    """Catches a repair that drops the titled blocks whose heading is their category."""
    vault = _vault(
        tmp_path,
        "## Decision: Paint the pier ^aa\n\nBlue.",
        "## Decision: Mend the rope ^bb\ncategory: harbour_work\n\nSoon.",
    )
    searched = {
        key: near._search(vault, query="", categories=[key]).get("total") for key in ("decision", "harbour_work")
    }

    assert _listed(vault, categories=["decision", "harbour_work"]) == {
        key: total for key, total in searched.items() if total
    }


@needs_fts5
@pytest.mark.parametrize("filters", [
    {"unit.category": {"$eq": "alpha"}}, {"unit.category": {"$in": ["alpha"]}},
], ids=["equal", "one of"])
def test_a_count_keeps_the_category_filter_of_its_request(tmp_path: Path, filters: dict) -> None:
    """Catches a count that drops the request's own category filter when it asks for another category."""
    vault = _vault(tmp_path, "- [alpha] First. ^aa", "- [zulu] Second. ^bb")

    counted = near._search(vault, query="", filters=filters, list_categories=True, categories=["alpha", "zulu"])

    assert "zulu" not in {entry["category"] for entry in counted["categories_in_use"]}
    assert {entry["category"]: entry["count"] for entry in counted["categories_in_use"]}.get("alpha", 1) == 1


def _store(stored: Path, *lines: str) -> None:  # noqa: F811
    """A page in the store for each line, the last one updated last."""
    commit(stored, puts=tuple(
        write.PagePut(f"{_KB}/Notes/note-{day}.md", page(f"Note {day}", day, f"2026-01-{day:02d}", line))
        for day, line in enumerate(lines, start=1)
    ))


def _asked(stored: Path, **arguments: Any) -> dict:  # noqa: F811
    return call(stored, "ask_memory", query="", result_level="unit", **arguments)


@pytest.mark.timeout(300)
def test_a_repeated_search_never_counts_with_the_filter_of_an_earlier_one(stored) -> None:  # noqa: F811
    """Catches a kept count that belongs to an equal search whose category came as a filter."""
    with store_thread(stored):
        _store(stored, "- [alpha] First. ^aa", "- [zulu] Second. ^bb", "- [zulu] Third. ^cc")
        cold = _asked(stored, categories=["alpha"])
        find_module.clear_cache()

        _asked(stored, filters={"unit.category": {"$in": ["alpha"]}})
        warm = _asked(stored, categories=["alpha"])

    assert "zulu (2)" in cold["user_summary"] and warm["user_summary"] == cold["user_summary"]


@pytest.mark.timeout(300)
def test_a_page_marked_for_deletion_leaves_a_repeated_list_and_its_next_page(
    stored, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
) -> None:
    """Catches a kept total or continuation that still holds a page whose deletion began after the first search."""
    leaving = f"{_KB}/Notes/note-2.md"
    real = lifecycle.tombstone_snapshot

    def marked(vault_root: Path) -> Any:
        snapshot = real(vault_root)
        return dataclasses.replace(
            snapshot, paths=snapshot.paths | {leaving}, fingerprint=f"{snapshot.fingerprint}:{leaving}",
        )

    with store_thread(stored):
        _store(stored, *(f"- [alpha] Words {index}. ^a{index}" for index in range(3)))
        first = _asked(stored, categories=["alpha"], limit=2)
        assert first["total"] == 3 and first["continuation"]
        monkeypatch.setattr(lifecycle, "tombstone_snapshot", marked)
        again = _asked(stored, categories=["alpha"], limit=2)

    assert [Path(hit["parent_path"]).stem for hit in again["hits"]] == ["note-3", "note-1"]
    assert again["total"] == 2 and "continuation" not in again


def _pages(stored: Path, more: str | None = None) -> dict:  # noqa: F811
    return call(
        stored, "ask_memory", query="lantern", result_level="page", mode="keyword", graph=False, limit=2,
        **({"continuation": more} if more else {}),
    )


@pytest.mark.timeout(300)
def test_only_an_owner_whom_a_rule_names_loses_the_ranked_next_page(stored) -> None:  # noqa: F811
    """Catches a position or an empty page that shows an owner that a page withheld from them matches, and a repair
    that takes paging from every owner of a vault with rules."""
    with store_thread(stored):
        _store(stored, *(f"Lantern words {index}." for index in range(5)))
        write_scope(stored)
        write_rule(stored, ceiling=egress.LEVEL_NONE)
        first = _pages(stored)
        assert len(first["hits"]) == 2 and _pages(stored, first["continuation"])["offset"] == 2

        write_rule(stored, ceiling=egress.LEVEL_NONE, audience="owner")
        ruled = _pages(stored)

        assert len(ruled["hits"]) == 2
        assert {"more_may_match", "continuation", "offset", "list_changed"}.isdisjoint(ruled)
        with pytest.raises(cli_ops.OpError) as refused:
            _pages(stored, first["continuation"])
        assert refused.value.code == "INVALID_CONTINUATION"


@pytest.mark.parametrize("letter", ["a", "é", "\U00020000"], ids=["one byte", "two bytes", "four bytes"])
def test_a_continuation_after_the_longest_path_is_read_back(letter: str) -> None:
    """Catches a continuation that a page mints and the next call refuses, because escapes make a long path longer."""
    path = letter * (4000 // len(letter.encode())) + ".md"
    cursor = ul.Cursor(7, "0123456789abcdef", (0, "2026-03-01", path, 0))

    assert ul.decode(ul.encode(cursor, "a" * 16), "a" * 16) == cursor
