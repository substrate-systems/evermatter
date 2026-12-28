"""A search counts exactly what the same search would return, and pages only over what its reader may see."""

from __future__ import annotations

import dataclasses
import random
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

from evermatter import cli_ops, lexstore
from evermatter import find as find_module
from evermatter import unit_listing as ul
from evermatter.governance import egress, lifecycle
from evermatter.vault_store import write

_KB = "Knowledge Base"


def _vault(tmp_path: Path, *lines: str) -> Path:
    made = near._vault(tmp_path, {})
    for day, line in enumerate(lines, start=1):
        near._page(made, f"note-{day}", [line], day=day)
    near._refresh(made)
    return made


def _listed(made: Path, **arguments: Any) -> dict[str, int]:
    reply = near._search(made, query="", list_categories=True, **arguments)
    return {entry["category"]: entry["count"] for entry in reply["categories_in_use"]}


def _agrees(made: Path, *keys: str) -> dict[str, int]:
    """The counts of `keys`, each checked against the hits of the same search with that category."""
    listed = _listed(made, categories=list(keys))
    found = {key: len(near._search(made, query="", categories=[key], limit=50)["hits"]) for key in keys}
    assert listed == {key: hits for key, hits in found.items() if hits}
    return listed


@needs_fts5
def test_the_kind_of_a_statement_is_not_counted_as_its_category(tmp_path: Path) -> None:
    """Catches a count of `observation`, the kind of every plain statement, that takes in all of them."""
    made = _vault(tmp_path, "- [observation] First. ^aa", "- [goal] Second. ^bb", "- [rule] Third. ^cc")

    assert _listed(made, categories=["observation"]) == {"observation": 1}
    assert near._search(made, query="", categories=["observation"])["total"] == 1


@needs_fts5
def test_a_titled_block_counts_under_its_kind_only_without_a_category_of_its_own(tmp_path: Path) -> None:
    """Catches a repair that drops the titled blocks whose heading is their category."""
    made = _vault(
        tmp_path,
        "## Decision\n- id: pier\n\nPaint the pier blue.",
        "## Decision\n- id: rope\n- category: harbour_work\n\nMend the rope.",
    )

    assert _agrees(made, "decision", "harbour_work") == {"decision": 1, "harbour_work": 1}


@needs_fts5
def test_a_plain_heading_is_not_counted_as_a_statement(tmp_path: Path) -> None:
    """Catches a count that takes in a heading that forms no statement, and one that drops a heading that does."""
    made = _vault(
        tmp_path,
        *("## Goal\n\nWords.\n\n## Context\n\nMore words." for _ in range(3)),
        "## Goal\n- category: harbour_work\n\nWords.",
        "- [goal] Light the lamp. ^aa",
        "## Open questions\n- id: tide\n\nWhich tide?",
        "- [rule] Close the gate. ^bb",
    )

    assert _agrees(made, "goal", "context", "question", "rule", "harbour_work")["goal"] == 1
    assert _listed(made, categories=["open_questions"]) == {"question": 1}  # An alias counts under its own key.
    assert "goal (1)" in near._search(made, query="", categories=["lantern"])["user_summary"]


@needs_fts5
def test_a_statement_inside_a_block_is_not_counted_beside_it(tmp_path: Path) -> None:
    """Catches a count of lines and headings that belong to the block they stand in, which no search returns."""
    made = _vault(
        tmp_path,
        "## Decision\n- id: pier\n\nPaint it.\n\n- [goal] Light one. ^aa\n- [goal] Light two. ^bb",
        "## Open questions\n- id: tide\n\nWhich?\n\n- [question] How high? ^cc\n- [question] How low? ^dd",
        "## Decision\n- id: rope\n\nMend it.\n\n### Risk\n\nIt frays.\n\n### Evidence\n\nIt did.",
        "## Notes\n\n### Risk\n- id: storm\n\nA storm.\n\n- [goal] Light three. ^ee",
        "- [goal] Light four. ^ff",
    )

    assert _agrees(made, "goal", "question", "risk", "evidence", "decision")["goal"] == 1


@needs_fts5
def test_a_kind_that_one_project_uses_is_counted_on_its_pages(tmp_path: Path) -> None:
    """Catches a count that leaves out a heading that only some pages read as a statement, or takes it in on others."""
    made = near._vault(tmp_path, {})
    registry = made / _KB / "_Schema" / "semantic-language-registry.yaml"
    registry.parent.mkdir(parents=True, exist_ok=True)
    registry.write_text(
        "schema_version: 1\nkinds:\n  shop_plan:\n    description: What the shop does next.\n"
        "    scope:\n      projects: [shop]\n", encoding="utf-8",
    )
    near._page(made, "one", ["## Shop plan", "- id: one", "", "Open early."], project="shop")
    near._page(made, "two", ["## Shop plan", "- id: two", "- category: errand", "", "Buy rope."], project="shop")
    near._page(made, "three", ["## Shop plan", "", "Words.", "", "- [goal] Light one. ^aa"], project="boat")
    near._refresh(made)

    assert _agrees(made, "shop_plan", "errand", "goal") == {"shop_plan": 1, "errand": 1, "goal": 1}


def _mixed_page(pick: random.Random, number: int) -> str:
    """A page of statements, statement headings and plain headings, nested at random."""
    lines: list[str] = []
    for part in range(pick.randint(1, 6)):
        name = f"n{number}p{part}"
        shape = pick.randrange(4)
        if shape < 2:
            labels = ", ".join(pick.sample(["goal", "rule", "risk", "insight", "question", "harbour"], pick.randint(1, 2)))
            lines += [f"- [{labels}] Line {name}. ^{name}", ""]
            continue
        title = pick.choice(["Claim", "Decision", "Risk", "Open questions"] if shape == 2 else ["Goal", "Notes", "Observations"])
        lines += [f"{'#' * pick.randint(2, 4)} {title}"]
        if shape == 2 and pick.random() < 0.5:
            lines += [f"- id: {name}"] + ([f"- category: {pick.choice(['harbour', 'goal'])}"] if pick.random() < 0.5 else [])
        lines += ["", f"Words {name}.", ""]
    return "\n".join(lines)


@needs_fts5
def test_counts_of_mixed_pages_agree_with_the_search_and_with_reading_every_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a rule of the store's count that differs from how a page is read, in either direction."""
    pick = random.Random(4379)
    made = _vault(tmp_path, *(_mixed_page(pick, number) for number in range(28)))
    keys = ["goal", "rule", "risk", "insight", "question", "harbour", "claim", "decision", "notes"]

    counted = _agrees(made, *keys)
    monkeypatch.setattr(lexstore.LexicalStore, "_pages_to_interpret", lambda *_args: None)

    assert counted and _listed(made, categories=keys) == counted


@needs_fts5
def test_pages_whose_rows_decide_their_units_are_not_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a count that reads the common page with a `Claim` or a `Sources` heading, which costs a large vault
    its counts."""
    made = _vault(
        tmp_path, "## Claim\n\nIt holds.\n\n- [goal] Inside. ^aa",
        "- [goal] Outside. ^bb\n\n## Sources\n- context: say \"category\": now\n\nA book.",
    )
    listed = _listed(made, categories=["claim", "goal"])
    monkeypatch.setattr(lexstore._SelectedUnits, "served", lambda _view, _rows: iter(()))

    assert listed == {"claim": 1, "goal": 1} == _listed(made, categories=["claim", "goal"])


@needs_fts5
@pytest.mark.parametrize("field", ["unit.verdict", "unit.context"])
def test_a_filter_on_a_value_that_no_statement_has_counts_nothing(tmp_path: Path, field: str) -> None:
    """Catches a missing value that passes a one-of filter because the store answers NULL."""
    made = _vault(tmp_path, "- [goal] One. ^aa", "- [rule] Two. ^bb")
    asked = {"filters": {field: {"$in": ["refuted"]}}}

    assert _listed(made, categories=["goal", "rule"], **asked) == {}
    assert _listed(made, categories=["goal", "rule"]) == {"goal": 1, "rule": 1}


@needs_fts5
def test_a_category_written_as_the_heading_counts_under_the_written_word(tmp_path: Path) -> None:
    """Catches a count that takes a written plural for a heading without a category."""
    made = _vault(
        tmp_path, "## Claims\n- id: one\n- category: claims\n\nIt holds.", "## Claims\n- id: two\n\nIt holds too.",
        "## Outcomes\n- id: three\n- category: outcomes\n\nIt worked.",
    )

    assert _agrees(made, "claim", "claims", "result", "outcomes") == {"claim": 1, "claims": 1, "outcomes": 1}


@needs_fts5
def test_two_statements_with_one_anchor_count_as_the_search_returns_them(tmp_path: Path) -> None:
    """Catches a count of rows whose shared anchor leaves them without an address of their own."""
    made = _vault(tmp_path, "- [goal] Light one. ^aa\n- [goal] Light two. ^aa", "- [goal] Light three. ^bb")

    _agrees(made, "goal")


@needs_fts5
@pytest.mark.parametrize("filters", [
    {"unit.category": {"$eq": "alpha"}}, {"unit.category": {"$in": ["alpha"]}},
    {"unit.category": {"$ne": "alpha"}}, {"unit.kind": {"$eq": "observation"}},
    {"unit.category_key": {"$eq": "decisions"}}, {"unit.category_key": {"$ne": "alpha"}},
], ids=["equal", "one of", "not", "kind", "key", "not key"])
def test_a_filter_on_the_category_or_the_kind_gets_no_count(tmp_path: Path, filters: dict) -> None:
    """Catches a number from columns that only propose what such a filter matches."""
    made = _vault(tmp_path, "- [alpha, zulu] First. ^aa", "- [zulu, alpha] Second. ^bb")

    counted = near._search(made, query="", filters=filters, list_categories=True, categories=["alpha", "zulu"])

    assert not counted.get("categories_in_use") and "filters on the category or the kind" in counted["user_summary"]
    assert "alpha (" not in counted["user_summary"] and "zulu (" not in counted["user_summary"]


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
