"""Widened search: `widen_categories` adds the categories that accepted ties join to the asked ones.

The workflow under test is an agent calling search_memory on a real vault whose owner accepted
ties, and paging the complete list. Each check names what only a real vault catches: a related
line that takes an exact line's place, a tie followed the wrong way or past one step, a walk that
never ends, a cut that is not said, a `more` value that crosses between exact and widened
searches, a tie saved between pages that goes unsaid, and a fallback that serves a tie where the
complete list does not run.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_category_ties import (
    GUEST,
    accept,
    new_vault,
    propose_and_accept,
    refresh,
    save_ties,
    tie,
    write_page,
    write_ties_file,
)
from test_vault_store_migration import build_indexes, coordinator_url, migrate_apply  # noqa: F401
from test_vault_store_migration import vault as migration_vault  # noqa: F401

from evermatter import (
    category_ties,
    commands,
    freshness,
    lexstore,
    semantic_language_registry,
    unit_listing,
)
from evermatter import find as find_module
from evermatter.cli_ops import OpError
from evermatter.governance.principal import request_scope
from evermatter.vocabulary import registry

pytestmark = pytest.mark.skipif(not lexstore.fts5_available(), reason="this SQLite build lacks FTS5")


@pytest.fixture(autouse=True)
def _fresh_state() -> Iterator[None]:
    def clear() -> None:
        lexstore.reset_memo()
        lexstore.clear_stores()
        find_module.clear_cache()
        freshness.clear()
        registry.clear_cache()
        semantic_language_registry.clear_cache()

    clear()
    yield
    clear()


def search(
    vault: Path, categories: list[str] | None, *, widen: bool | None = None, limit: int = 15,
    more: str | None = None, query: str = "", **options: Any,
) -> dict[str, Any]:
    """One search_memory call as an agent sends it; `widen=None` leaves the option out."""
    find_module.clear_cache()
    widening = {} if widen is None else {"widen_categories": widen}
    return commands.op_ask_memory(
        vault, query=query, categories=categories, scope="kb-only", limit=limit,
        continuation=more, graph=False, **{"mode": "keyword", **options}, **widening,
    )


def lines(reply: dict[str, Any]) -> list[str]:
    return [hit["excerpt"] for hit in reply["hits"]]


def reasons(reply: dict[str, Any]) -> list[str | None]:
    return [hit.get("related_reason") for hit in reply["hits"]]


def payload(continuation: str) -> dict[str, Any]:
    raw = continuation.removeprefix("ul1.").upper()
    return json.loads(base64.b32decode(raw + "=" * (-len(raw) % 8)))


@pytest.fixture
def kitchen(tmp_path: Path) -> Path:
    """Directions, goals and visions, with the oldest page first; ties accepted as the owner would."""
    vault = new_vault(tmp_path, {
        "d1": [("direction", "points up")],
        "m1": [("menu_direction", "menu slides down")],
        "d2": [("direction", "list goes down")],
        "g1": [("goal", "ship the oven")],
        "v1": [("vision", "a calm kitchen")],
        "n1": [("north_star", "one oven for all")],
    })
    propose_and_accept(vault, {
        "menu-direction": ("kind_of", "menu_direction", "direction"),
        "vision-goal": ("related", "vision", "goal"),
        "north-vision": ("kind_of", "north_star", "vision"),
    })
    save_ties(vault, {"north-direction": tie("kind_of", "north_star", "direction")})
    return vault


# --- 2.1 What a widened search adds ------------------------------------------------------------


def test_a_widened_search_lists_exact_lines_then_the_narrower_kinds_with_their_reason(kitchen: Path) -> None:
    reply = search(kitchen, ["direction"], widen=True)

    # north_star is tied to direction only by a proposed tie, which adds nothing.
    assert lines(reply) == ["list goes down", "points up", "menu slides down"]
    assert reasons(reply) == [None, None, "a kind of direction"]
    assert (reply["total"], reply["tiers"]) == (3, {"exact": 2, "related": 1})
    assert reply["user_summary"] == "Found 3 matches: 2 exact, 1 related."


def test_a_narrower_kind_does_not_widen_to_its_broader_category(kitchen: Path) -> None:
    reply = search(kitchen, ["menu_direction"], widen=True)

    assert lines(reply) == ["menu slides down"]
    assert reply["tiers"] == {"exact": 1, "related": 0}


def test_a_related_tie_adds_one_step_and_brings_no_kind_of_the_other_end(kitchen: Path) -> None:
    reply = search(kitchen, ["goal"], widen=True)

    assert lines(reply) == ["ship the oven", "a calm kitchen"]
    assert reasons(reply) == [None, "related to goal"]


# --- 2.2 The expansion ---------------------------------------------------------------------------


def test_a_cycle_of_ties_ends_and_adds_each_category_once(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {"a": [("alpha", "first")], "b": [("beta", "second")]})
    write_ties_file(vault, {
        "alpha-beta": tie("kind_of", "alpha", "beta", category_ties.ACCEPTED),
        "beta-alpha": tie("kind_of", "beta", "alpha", category_ties.ACCEPTED),
    })

    assert category_ties.expand_categories(vault, ["alpha"]).added == ("beta",)
    assert lines(search(vault, ["alpha"], widen=True)) == ["first", "second"]


def test_an_expansion_past_sixty_four_categories_is_cut_and_said(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {
        "g": [("goal", "the goal")], "early": [("step_00", "kept step")], "late": [("step_79", "cut step")],
    })
    write_ties_file(vault, {
        f"step-{n:02d}": tie("kind_of", f"step_{n:02d}", "goal", category_ties.ACCEPTED) for n in range(80)
    })

    widened = category_ties.expand_categories(vault, ["goal"])
    reply = search(vault, ["goal"], widen=True)

    assert (len(widened.categories), widened.left_out) == (64, 17)
    assert lines(reply) == ["the goal", "kept step"]
    assert reply["user_summary"] == (
        "Found 2 matches: 1 exact, 1 related. 17 tied categories were left out, because a widened "
        "search covers at most 64 categories."
    )


def test_asked_categories_are_never_cut_and_only_added_ones_are(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {"g": [("step_00", "the first step")]})
    asked = [f"step_{n:02d}" for n in range(70)]
    write_ties_file(vault, {"aim-step": tie("kind_of", "aim", "step_00", category_ties.ACCEPTED)})

    widened = category_ties.expand_categories(vault, asked)

    assert (widened.asked, widened.added, widened.left_out) == (tuple(asked), (), 1)


def test_a_widened_search_reads_its_candidates_once(kitchen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a widened search that runs one search per category and merges them."""
    calls: list[Any] = []
    real = find_module.find

    def counted(*args: Any, **kwargs: Any) -> Any:
        calls.append(kwargs.get("categories"))
        return real(*args, **kwargs)

    monkeypatch.setattr(find_module, "find", counted)

    search(kitchen, ["direction"], widen=True)

    assert calls == [["direction", "menu_direction"]]


# --- 2.3 Exact lines before related ones, on every page ------------------------------------------


@pytest.mark.parametrize(("query", "store"), [("", False), ("o", False), ("", True)])
def test_related_lines_never_push_exact_lines_off_a_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest, query: str, store: bool,
) -> None:
    pages: dict[str, list[tuple[str, str]]] = {f"g{n}": [("goal", f"goal {n}")] for n in range(3)}
    pages["g0"] = [("goal, vision", "goal 0")]
    pages.update({f"v{n:02d}": [("vision", f"vision {n}.{u}") for u in range(20)] for n in range(10)})
    if store:
        vault = request.getfixturevalue("migration_vault")
        for day, (name, statements) in enumerate(pages.items(), start=1):
            write_page(vault, name, statements, updated=f"2026-01-{day:02d}")
        freshness.clear()
        build_indexes(vault)
    else:
        vault = new_vault(tmp_path, pages)
    if query:
        # A newer superseded match still comes after the two current exact matches.
        demoted = vault / "Knowledge Base" / "Notes" / "g0.md"
        body = demoted.read_text(encoding="utf-8").replace("status: active", "status: superseded")
        demoted.write_text(body.replace("updated: 2026-01-01", "updated: 2026-02-01"), encoding="utf-8")
        refresh(vault)
    propose_and_accept(vault, {"vision-goal": ("related", "vision", "goal")})
    if store:
        assert migrate_apply(vault) == 0
    real = lexstore.search_semantic_units_result
    reads = []

    def measured(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        reads.append(len(result.value or ()))
        return result

    monkeypatch.setattr(lexstore, "search_semantic_units_result", measured)

    first = search(vault, ["goal"], widen=True, limit=2, query=query)
    first_reads = sum(reads)
    reads.clear()
    second = search(vault, ["goal"], widen=True, limit=2, more=first["continuation"], query=query)

    assert lines(first) == ["goal 2", "goal 1"]
    assert lines(second) == ["goal 0", "vision 9.0"]
    assert (first["total"], first["total_exact"], first["tiers"]) == (203, True, {"exact": 3, "related": 200})
    assert first["user_summary"] == "Found 2 of 203 matches: 3 exact, 200 related."
    assert second["user_summary"] == "Showing matches 3 to 4 of 203: 3 exact, 200 related."
    # The exact-list prefix for this page size is eight rows, including its look-ahead.
    assert first_reads <= 8
    assert sum(reads) <= 8


def test_a_widened_list_pages_past_one_hundred(tmp_path: Path) -> None:
    pages: dict[str, list[tuple[str, str]]] = {f"g{n}": [("goal", f"goal {n}.{u}") for u in range(10)] for n in range(4)}
    pages.update({f"v{n:02d}": [("vision", f"vision {n}.{u}") for u in range(10)] for n in range(13)})
    vault = new_vault(tmp_path, pages)
    propose_and_accept(vault, {"vision-goal": ("related", "vision", "goal")})

    first = search(vault, ["goal"], widen=True, limit=100)
    second = search(vault, ["goal"], widen=True, limit=100, more=first["continuation"])

    assert (first["total"], len(first["hits"]), "continuation" in first) == (170, 100, True)
    assert second["user_summary"] == "Showing matches 101 to 170 of 170: 40 exact, 130 related."
    assert len(set(lines(first) + lines(second))) == 170


def test_each_tier_keeps_the_order_of_its_own_exact_search(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {
        "a": [("goal", "oven warm")], "b": [("vision", "oven hot")], "c": [("goal", "oven cold")],
        "d": [("vision", "kettle")], "e": [("vision", "oven bright")],
    })
    propose_and_accept(vault, {"vision-goal": ("related", "vision", "goal")})

    widened = search(vault, ["goal"], widen=True, query="oven")
    goal = search(vault, ["goal"], query="oven")
    vision = search(vault, ["vision"], query="oven")

    assert lines(widened) == lines(goal) + lines(vision) == ["oven cold", "oven warm", "oven bright", "oven hot"]


# --- 2.4 More values and the request digest ------------------------------------------------------


def test_widen_false_is_the_exact_search_byte_for_byte(kitchen: Path) -> None:
    omitted = search(kitchen, ["direction"], limit=1)
    off = search(kitchen, ["direction"], widen=False, limit=1)

    assert json.dumps(off, sort_keys=True) == json.dumps(omitted, sort_keys=True)
    # An exact more value carries no tier, so it keeps the bytes it had before tiers existed.
    assert set(payload(omitted["continuation"])) == {"v", "r", "p", "g", "a"}
    assert "tiers" not in omitted and all("related_reason" not in hit for hit in omitted["hits"])


def test_a_more_value_continues_only_its_own_kind_of_search(kitchen: Path) -> None:
    exact = search(kitchen, ["direction"], limit=1)["continuation"]
    widened = search(kitchen, ["direction"], widen=True, limit=1)["continuation"]

    with pytest.raises(OpError) as exact_on_widened:
        search(kitchen, ["direction"], widen=True, limit=1, more=exact)
    with pytest.raises(OpError) as widened_on_exact:
        search(kitchen, ["direction"], limit=1, more=widened)

    for refused in (exact_on_widened.value, widened_on_exact.value):
        assert (refused.code, refused.message) == (
            "INVALID_CONTINUATION", "This more value continues a different search.",
        )
        assert "same arguments as the first call" in refused.remediation
    assert payload(widened)["t"] == 0


def test_a_tie_accepted_between_pages_is_said(tmp_path: Path) -> None:
    vault = new_vault(tmp_path, {
        "g0": [("goal", "goal 0")], "g1": [("goal", "goal 1")], "v": [("vision", "a calm kitchen")],
    })
    save_ties(vault, {"vision-goal": tie("related", "vision", "goal")})
    first = search(vault, ["goal"], widen=True, limit=1)

    accept(vault, "vision-goal")
    second = search(vault, ["goal"], widen=True, limit=1, more=first["continuation"])

    assert (first["tiers"], "list_changed" in first) == ({"exact": 2, "related": 0}, False)
    assert second["list_changed"] is True
    assert "The memory changed since the first page" in second["user_summary"]


# --- 2.5 Tier counts ----------------------------------------------------------------------------


def test_the_first_line_counts_both_tiers(tmp_path: Path) -> None:
    pages = {f"g{n:02d}": [("goal", f"goal {n}")] for n in range(12)}
    pages.update({f"v{n}": [("vision", f"vision {n}")] for n in range(5)})
    vault = new_vault(tmp_path, pages)
    propose_and_accept(vault, {"vision-goal": ("related", "vision", "goal")})

    reply = search(vault, ["goal"], widen=True, limit=15)

    assert (reply["total"], reply["tiers"], "continuation" in reply) == (17, {"exact": 12, "related": 5}, True)
    assert reply["tiers"]["exact"] + reply["tiers"]["related"] == reply["total"]
    assert reply["user_summary"] == "Found 15 of 17 matches: 12 exact, 5 related."


# --- 2.6 Refusals and fallbacks -----------------------------------------------------------------


def test_widening_without_categories_is_refused_before_any_search(kitchen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a widened request whose categories sit in a filter, which no tie can widen."""
    monkeypatch.setattr(find_module, "find", lambda *args, **kwargs: pytest.fail("a search ran"))

    with pytest.raises(OpError) as refused:
        search(kitchen, None, widen=True, filters={"unit.category": {"$eq": "goal"}})

    assert refused.value.code == "INVALID_ARGUMENT"
    assert "options.categories" in refused.value.remediation
    assert "leave out widen_categories" in refused.value.remediation


def test_a_category_list_is_never_widened(kitchen: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a count of named categories that silently counts their tied ones too."""
    monkeypatch.setattr(find_module, "find", lambda *args, **kwargs: pytest.fail("a search ran"))

    with pytest.raises(OpError) as refused:
        search(kitchen, ["goal"], widen=True, list_categories=True)

    assert refused.value.code == "INVALID_ARGUMENT"
    assert "Leave out widen_categories, or leave out list_categories" in refused.value.remediation


def test_a_short_widened_search_names_no_near_categories(tmp_path: Path) -> None:
    """Catches near categories offered for a search that already holds its tied categories."""
    from evermatter import epistemic_graph

    vault = new_vault(tmp_path, {
        "g": [("goal", "ship the oven")], "v": [("vision", "a calm kitchen")],
        "s": [("shop_goal", "sell more bread")],
    })
    propose_and_accept(vault, {"vision-goal": ("related", "vision", "goal")})
    # The categories in use are read from the relation graph, which the store builds in the background.
    epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()

    exact = search(vault, ["goal"])
    widened = search(vault, ["goal"], widen=True)

    assert "near_categories" in exact
    assert lines(widened) == ["ship the oven", "a calm kitchen"]
    assert "near_categories" not in widened


@pytest.mark.parametrize(
    ("options", "clause"),
    [
        pytest.param({"relations": ["supports"]}, "because of the relation check.", id="relation check"),
        pytest.param({"result_level": "page"}, "because this is a page search.", id="page search"),
        pytest.param(
            {"query": "oven", "mode": "hybrid"},
            "because a search ranked by its text has no complete list; set mode to keyword to add them.",
            id="ranked search",
        ),
    ],
)
def test_a_search_without_a_complete_list_runs_exactly_and_says_why(
    kitchen: Path, options: dict[str, Any], clause: str, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from evermatter import epistemic_graph

    # A relation check reads the relation graph, which the store builds in the background.
    epistemic_graph.EpistemicGraphIndex(kitchen).rebuild_all()
    asked: list[Any] = []
    real = find_module.find

    def counted(*args: Any, **kwargs: Any) -> Any:
        asked.append(kwargs.get("categories"))
        return real(*args, **kwargs)

    monkeypatch.setattr(find_module, "find", counted)

    reply = search(kitchen, ["goal"], widen=True, **options)

    # Decided before the search runs: one exact search, never a widened one served again exactly.
    assert asked == [["goal"]]
    assert reply["user_summary"].endswith(f"Related categories were not added {clause}")
    assert "tiers" not in reply
    assert all("related_reason" not in hit for hit in reply["hits"])
    assert "a calm kitchen" not in str(reply["hits"])


def test_a_guest_is_never_served_a_tie(kitchen: Path) -> None:
    with request_scope(GUEST):
        reply = search(kitchen, ["goal"], widen=True)

    assert lines(reply) == ["ship the oven"]
    assert reply["user_summary"] == (
        "Found 1 match. Related categories were not added because this connection cannot use category ties."
    )


# --- A list the store cannot page is read whole only up to a bound -------------------------------


def _mixed_pages(tmp_path: Path) -> Path:
    """Two asked statements, one of them a heading, and 24 related ones, half of them in the project `bakery`."""
    vault = new_vault(tmp_path, {
        "g": [("goal", "a compact goal")],
        "v": [("vision", f"vision {n}") for n in range(12)],
        "w": [("vision", f"bakery vision {n}") for n in range(12)],
    })
    notes = vault / "Knowledge Base" / "Notes"
    rich = (notes / "g.md").read_text(encoding="utf-8").replace("# g\n", "# g\n\n## Decision\n- category: goal\n\nA goal told at length.\n\n## Lines\n")
    (notes / "g.md").write_text(rich, encoding="utf-8")
    for name in ("g", "w"):
        page = notes / f"{name}.md"
        page.write_text(page.read_text(encoding="utf-8").replace("status: active", "project: bakery\nstatus: active"), encoding="utf-8")
    refresh(vault)
    propose_and_accept(vault, {"vision-goal": ("related", "vision", "goal")})
    return vault


def _reads(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    real, reads = lexstore.search_semantic_units_result, []

    def measured(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        reads.append(len(result.value or ()))
        return result

    monkeypatch.setattr(lexstore, "search_semantic_units_result", measured)
    return reads


def test_a_short_list_with_a_heading_statement_stays_widened(tmp_path: Path) -> None:
    reply = search(_mixed_pages(tmp_path), ["goal"], widen=True, limit=3)

    assert (reply["total"], reply["tiers"]) == (26, {"exact": 2, "related": 24})


def test_a_long_list_the_store_cannot_seek_is_served_exactly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches one heading statement that makes every page of a long widened list read the whole of it."""
    vault = _mixed_pages(tmp_path)
    monkeypatch.setattr(unit_listing, "WIDENED_WHOLE_MAX", 20)
    reads = _reads(monkeypatch)

    reply = search(vault, ["goal"], widen=True, limit=1)

    assert (len(reply["hits"]), reply["total"]) == (1, 2)
    assert "tiers" not in reply
    assert reply["user_summary"].endswith(
        "Related categories were not added because the search would have to check more than 20 matches; "
        "narrow it with a project, a page type or fewer categories."
    )
    assert max(reads) <= 8

    # The next page goes on over the same exact list and says the same.
    second = search(vault, ["goal"], widen=True, limit=1, more=reply["continuation"])
    assert sorted([*lines(reply), *lines(second)]) == ["A goal told at length.", "a compact goal"]
    assert (second["total"], "continuation" in second, "tiers" in second) == (2, False, False)
    assert "Related categories were not added because" in second["user_summary"]


@pytest.mark.parametrize("narrow", [{"projects": ["bakery"]}, {"filters": {"page.project": {"$contains": "bakery"}}}])
def test_a_page_filter_narrows_the_list_before_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, narrow: dict[str, Any],
) -> None:
    """Catches advice to name a project that does not help, because the bound counts the other projects too."""
    vault = _mixed_pages(tmp_path)
    monkeypatch.setattr(unit_listing, "WIDENED_WHOLE_MAX", 20)
    reads = _reads(monkeypatch)

    reply = search(vault, ["goal"], widen=True, limit=3, **narrow)

    assert (reply["total"], reply["tiers"]) == (14, {"exact": 2, "related": 12})
    assert max(reads) == 14
