"""A short category search names the categories in use near the asked one, an agent can list the categories
in use, and the save tools tell close categories apart.

Pins OpenSpec change ``name-near-categories-and-list-signals``: the near categories of a search through
``options.categories`` that finds fewer than three units (D1, D2), ``options.list_categories`` (D7), and the
save tools' category text (D8). Every count reads the complete list of the same request, so it falls within
its filters, scope and caller.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from evermatter import category_counts, commands, epistemic_graph, freshness, lexstore
from evermatter import find as find_module
from evermatter.governance.principal import library_scope

needs_fts5 = pytest.mark.skipif(not lexstore.fts5_available(), reason="this SQLite build lacks FTS5")


@pytest.fixture(autouse=True)
def _fresh_state() -> Any:
    from evermatter.vocabulary import usage

    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()
    freshness.clear()
    usage._IN_USE.clear()
    yield
    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()
    freshness.clear()
    usage._IN_USE.clear()


# --- A vault: each page holds statements of one category, in one project -----------------------


def _page(vault: Path, name: str, lines: list[str], *, project: str | None = None, day: int = 1) -> None:
    path = vault / "Knowledge Base" / "Notes" / f"{name}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    page_id = uuid.uuid5(uuid.NAMESPACE_URL, f"near-categories:{name}")
    project_line = f"project: {project}\n" if project else ""
    path.write_text(
        f"---\ntype: insight\ntitle: {name}\nexomem_id: {page_id}\nstatus: active\n{project_line}"
        f"updated: 2026-11-{day:02d}\n---\n\n# {name}\n\n" + "\n".join(lines) + "\n",
        encoding="utf-8",
    )


def _statements(category: str, count: int, label: str) -> list[str]:
    return [f"- [{category}] {label} statement {index} ^{label}{index}" for index in range(count)]


def _vault(tmp_path: Path, pages: dict[str, tuple[str, int, str | None]]) -> Path:
    """A vault of pages named by key, each `(category, statements, project)`; the graph rows are built."""
    from conftest import initialize_vault_state_offline

    vault = tmp_path / "vault"
    vault.mkdir()
    initialize_vault_state_offline(vault, source="near categories fixture")
    for day, (name, (category, count, project)) in enumerate(sorted(pages.items()), start=1):
        _page(vault, name, _statements(category, count, name.replace("-", "")), project=project, day=day)
    _refresh(vault)
    return vault


def _refresh(vault: Path) -> None:
    paths = sorted(vault.rglob("*.md"))
    entries = [(str(path), freshness.stat_signature(path)) for path in paths]
    freshness.seed(vault, "kb", entries)
    freshness.seed(vault, "vault", entries)
    lexstore.ensure_fresh(vault)
    with library_scope():
        epistemic_graph.EpistemicGraphIndex(vault).rebuild_all()
    find_module.clear_cache()


def _goal_vault(tmp_path: Path) -> Path:
    """12 `aim` statements, 3 `shop_goal` statements, 4 `rule` statements and no `goal` statement."""
    return _vault(tmp_path, {
        "aims": ("aim", 12, None),
        "shop-goals": ("shop_goal", 3, None),
        "rules": ("rule", 4, None),
    })


def _search(vault: Path, **arguments: Any) -> dict:
    arguments.setdefault("scope", "kb-only")
    arguments.setdefault("mode", "keyword")
    arguments.setdefault("graph", False)
    return commands.op_ask_memory(vault, **arguments)


# --- Near categories -------------------------------------------------------------------------


@needs_fts5
def test_a_search_for_an_unused_category_names_the_categories_in_use_near_it(tmp_path: Path) -> None:
    """Catches a short search that leaves the agent guessing: it must name the close spelling first,
    then the most used category, each with the count the same request would return."""
    vault = _goal_vault(tmp_path)

    reply = _search(vault, query="", categories=["goal"])

    assert reply["hits"] == []
    assert reply["near_categories"][:2] == [
        {"category": "shop_goal", "count": 3, "why": "spelled like goal"},
        {"category": "aim", "count": 12, "why": "often used"},
    ]
    assert reply["user_summary"] == (
        "Found no matches. Categories in use near goal: shop_goal (3), aim (12), rule (4)."
    )


@needs_fts5
def test_a_search_with_three_matches_is_byte_for_byte_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a search that found enough getting suggestions, or any other change to its reply."""
    vault = _goal_vault(tmp_path)

    with_counts = _search(vault, query="", categories=["shop_goal"])
    find_module.clear_cache()
    monkeypatch.setattr(commands, "_count_categories", lambda *args, **kwargs: None)
    before_this_change = _search(vault, query="", categories=["shop_goal"])

    assert with_counts["user_summary"] == "Found 3 matches."
    assert json.dumps(with_counts, sort_keys=True) == json.dumps(before_this_change, sort_keys=True)



@needs_fts5
def test_a_project_scoped_search_counts_only_that_projects_units(tmp_path: Path) -> None:
    """Catches a vault-wide count that promises lines the scoped search cannot return, and a
    category the scope never uses being named with a zero count."""
    vault = _vault(tmp_path, {
        "aims": ("aim", 10, None),
        "shop-aims": ("aim", 2, "shop"),
        "shop-goals": ("shop_goal", 3, None),
    })

    reply = _search(vault, query="", categories=["goal"], projects=["shop"])

    assert reply["near_categories"] == [{"category": "aim", "count": 2, "why": "often used"}]
    assert reply["user_summary"] == "Found no matches. Categories in use near goal: aim (2)."


@needs_fts5
def test_a_registered_category_that_no_statement_carries_is_not_named(tmp_path: Path) -> None:
    """Catches candidates taken from the registry instead of from the statements in use."""
    from evermatter import semantic_language_registry

    vault = _goal_vault(tmp_path)
    overlay = semantic_language_registry.registry_path(vault)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        "schema_version: 1\ncategories:\n  goals_ahead:\n    description: An aim for later\n"
        "kinds: {}\n",
        encoding="utf-8",
    )
    _refresh(vault)

    reply = _search(vault, query="", categories=["goal"])

    assert "goals_ahead" not in {entry["category"] for entry in reply["near_categories"]}
    assert reply["near_categories"][0] == {"category": "shop_goal", "count": 3, "why": "spelled like goal"}


@needs_fts5
def test_one_or_two_matches_also_name_near_categories(tmp_path: Path) -> None:
    """Catches a threshold that fires only on zero, missing a word the owner rarely used."""
    vault = _vault(tmp_path, {
        "aims": ("aim", 5, None),
        "goal-once": ("goal", 1, None),
        "shop-goals": ("shop_goal", 3, None),
    })

    reply = _search(vault, query="", categories=["goal"])

    assert len(reply["hits"]) == 1
    assert reply["user_summary"] == "Found 1 match. Categories in use near goal: shop_goal (3), aim (5)."
    assert "goal" not in {entry["category"] for entry in reply["near_categories"]}


@needs_fts5
def test_a_count_past_one_page_of_the_complete_list_counts_every_unit(tmp_path: Path) -> None:
    """Catches a count that stops at the first page of the complete list and reports it as the total."""
    from evermatter import unit_listing

    over_one_page = unit_listing.PAGE_CAP + 5
    vault = _vault(tmp_path, {"aims": ("aim", over_one_page, None), "shop-goals": ("shop_goal", 3, None)})

    reply = _search(vault, query="", categories=["goal"])

    assert reply["near_categories"] == [
        {"category": "shop_goal", "count": 3, "why": "spelled like goal"},
        {"category": "aim", "count": over_one_page, "why": "often used"},
    ]


@needs_fts5
def test_the_categories_in_use_are_read_once_until_a_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a graph read on every short search, and a cached list that outlives a write."""
    from evermatter.vocabulary import usage

    vault = _goal_vault(tmp_path)
    reads: list[str] = []
    real_rows = usage._graph_rows

    def counted_rows(*args: Any, **kwargs: Any) -> Any:
        reads.append(args[1])
        return real_rows(*args, **kwargs)

    monkeypatch.setattr(usage, "_graph_rows", counted_rows)

    first = _search(vault, query="", categories=["goal"])
    second = _search(vault, query="", categories=["goal"])
    assert len(reads) == 1
    assert first["near_categories"] == second["near_categories"]

    _page(vault, "more-shop-goals", _statements("shop_goal", 2, "moreshopgoals"), day=20)
    _refresh(vault)
    third = _search(vault, query="", categories=["goal"])

    assert len(reads) == 2
    assert third["near_categories"][0] == {"category": "shop_goal", "count": 5, "why": "spelled like goal"}


@needs_fts5
def test_registered_only_usage_counts_are_unchanged(tmp_path: Path) -> None:
    """Catches the unregistered mode leaking into the registry's own usage counts."""
    from evermatter import semantic_language_registry
    from evermatter.vocabulary import registry, usage

    vault = _vault(tmp_path, {"aims": ("aim", 4, None), "decisions": ("decision", 2, None)})
    snapshot = registry.load(semantic_language_registry.CATEGORY_SPEC, vault)

    with library_scope():
        registered = usage.categories(vault, snapshot)
        in_use = usage.categories(vault, snapshot, unregistered=True)

    assert dict(registered.counts) == {"decision": 2}
    assert dict(in_use.counts) == {"aim": 4, "decision": 2}


@needs_fts5
def test_the_same_request_gives_the_same_bytes_warm_and_with_every_cache_cleared(tmp_path: Path) -> None:
    """Catches near categories that depend on what a process happens to hold in memory."""
    from evermatter.vocabulary import usage

    vault = _goal_vault(tmp_path)
    warm_up = _search(vault, query="", categories=["goal"])
    warm = _search(vault, query="", categories=["goal"])
    lexstore.reset_memo()
    lexstore.clear_stores()
    find_module.clear_cache()
    usage._IN_USE.clear()
    cold = _search(vault, query="", categories=["goal"])

    def shown(reply: dict) -> str:
        return json.dumps([reply["user_summary"], reply["near_categories"]], ensure_ascii=False)

    assert shown(warm_up) == shown(warm) == shown(cold)


@needs_fts5
def test_a_request_out_of_time_leaves_the_field_out_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a count that overruns the request's deadline, or a field dropped without a word."""
    from evermatter import request_budget

    vault = _goal_vault(tmp_path)
    # More time kept back for the reply than the request has: the counts cannot start.
    monkeypatch.setattr(category_counts, "RESERVE_SECONDS", 10_000.0)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=120.0))
    try:
        reply = _search(vault, query="", categories=["goal"])
    finally:
        request_budget.reset_current(token)

    assert "near_categories" not in reply
    assert reply["user_summary"] == "Found no matches."
    assert "near_categories_skipped_for_time" in reply["diagnostics"]


@needs_fts5
def test_a_guest_a_page_search_and_a_relation_check_get_no_near_categories(tmp_path: Path) -> None:
    """Catches counts reaching a caller that may be withheld pages, or a search whose filters are
    checked on its hits, where the complete list does not run."""
    from evermatter.governance.principal import RequestPrincipal, request_scope

    vault = _goal_vault(tmp_path)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", resolved=True)):
        guest = _search(vault, query="", categories=["goal"])
    page_search = _search(vault, query="", categories=["goal"], result_level="page")
    relation_check = _search(vault, query="", categories=["goal"], relations=["supports"])

    for reply in (guest, page_search, relation_check):
        assert "near_categories" not in reply
        assert "Categories in use" not in reply["user_summary"]


# --- The list of the categories in use (D7) ----------------------------------------------------


def _shop_vault(tmp_path: Path) -> Path:
    """9 `goal` and 2 `aim` statements in project `shop`, and 4 `rule` statements outside it."""
    return _vault(tmp_path, {
        "shop-goals": ("goal", 9, "shop"),
        "shop-aims": ("aim", 2, "shop"),
        "rules": ("rule", 4, None),
    })


@needs_fts5
def test_a_list_with_only_a_project_scope_counts_that_projects_categories(tmp_path: Path) -> None:
    """Catches a list that needs a filter to run, counts outside the scope, or names a zero count."""
    vault = _shop_vault(tmp_path)

    reply = _search(vault, query="", projects=["shop"], list_categories=True)

    assert reply == {
        "user_summary": "Found 2 categories in use: goal (9), aim (2).",
        "categories_in_use": [{"category": "goal", "count": 9}, {"category": "aim", "count": 2}],
        "categories_beyond_pool": 0,
        "categories_not_counted": 0,
    }


@needs_fts5
def test_a_list_says_how_many_categories_lie_beyond_the_counted_pool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a list cut at the pool that reads as complete."""
    vault = _shop_vault(tmp_path)
    monkeypatch.setattr(category_counts, "POOL_CAP", 2)

    reply = _search(vault, query="", list_categories=True)

    assert reply["categories_in_use"] == [{"category": "goal", "count": 9}, {"category": "rule", "count": 4}]
    assert reply["categories_beyond_pool"] == 1
    assert reply["user_summary"] == (
        "Found 2 categories in use: goal (9), rule (4)."
        " 1 less used category was not counted; name them in categories to count them."
    )


@needs_fts5
def test_a_list_that_names_categories_counts_those_within_the_request(tmp_path: Path) -> None:
    """Catches named categories lost to the most-used pool, or counted outside the scope."""
    vault = _shop_vault(tmp_path)

    reply = _search(vault, query="", categories=["aim", "rule"], projects=["shop"], list_categories=True)

    assert reply["categories_in_use"] == [{"category": "aim", "count": 2}]
    assert reply["categories_beyond_pool"] == 0


@needs_fts5
def test_a_list_out_of_time_says_how_many_categories_were_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a list that overruns the deadline, or an empty list that reads as no categories in use."""
    from evermatter import request_budget

    vault = _shop_vault(tmp_path)
    monkeypatch.setattr(category_counts, "RESERVE_SECONDS", 10_000.0)
    token = request_budget.set_current(request_budget.RequestBudget(seconds=120.0))
    try:
        reply = _search(vault, query="", list_categories=True)
    finally:
        request_budget.reset_current(token)

    assert reply == {
        "user_summary": "The time ran out before the categories in use were counted, so none are listed.",
        "categories_in_use": [],
        "categories_beyond_pool": 0,
        "categories_not_counted": 3,
        "diagnostics": ["categories_in_use_skipped_for_time"],
    }


@needs_fts5
def test_a_list_refuses_query_text_and_a_next_page_naming_the_fix(tmp_path: Path) -> None:
    """Catches a count of a ranked search, which has no true count, and a page token the list never mints."""
    from evermatter.cli_ops import OpError

    vault = _shop_vault(tmp_path)

    with pytest.raises(OpError, match="query text"):
        _search(vault, query="oven", list_categories=True)
    with pytest.raises(OpError, match="no further page"):
        _search(vault, query="", list_categories=True, continuation="next-page")


@needs_fts5
def test_a_guest_and_a_relation_check_get_no_category_list(tmp_path: Path) -> None:
    """Catches counts reaching a caller that may be withheld pages, and a list where the complete list
    does not run."""
    from evermatter.governance.principal import RequestPrincipal, request_scope

    vault = _shop_vault(tmp_path)

    with request_scope(RequestPrincipal(audience_id="external", surface="mcp", resolved=True)):
        guest = _search(vault, query="", list_categories=True)
    relation_check = _search(vault, query="", list_categories=True, relations=["supports"])

    assert guest == {"user_summary": "The list of categories in use is not available to this caller."}
    assert "categories_in_use" not in relation_check
    assert relation_check["user_summary"].startswith("The categories in use cannot be counted for this search")


@needs_fts5
def test_the_same_list_request_gives_the_same_bytes(tmp_path: Path) -> None:
    """Catches a list whose order or counts depend on a cache or a dict's order."""
    vault = _shop_vault(tmp_path)

    from evermatter.vocabulary import usage

    first = _search(vault, query="", list_categories=True)
    warm = _search(vault, query="", list_categories=True)
    usage._IN_USE.clear()
    find_module.clear_cache()
    cold = _search(vault, query="", list_categories=True)

    assert json.dumps(first) == json.dumps(warm) == json.dumps(cold)


# --- The rules, on their own -------------------------------------------------------------------


def test_close_spelling_is_a_shared_part_or_a_short_edit() -> None:
    """Catches a spelling rule that drifts from the one another engine ports byte for byte."""
    assert category_counts.close("goal", "shop_goal")
    # A shared part shorter than three characters does not count.
    assert not category_counts.close("to_x", "to_yyyy")
    # A five-letter key: one changed letter is close, two are not.
    assert category_counts.close("rules", "rulez")
    assert not category_counts.close("rules", "rubez")
    # A longer key allows two.
    assert category_counts.close("decision", "decisoin")
    assert not category_counts.close("decision", "dexisoin")
    # Distance counts code points, not bytes.
    assert category_counts.edit_distance("café", "cafe") == 1


def test_the_candidate_pool_never_exceeds_the_shortcut_bound() -> None:
    """Catches a pool that grows with the vault's vocabulary instead of staying a bounded union."""
    in_use = {f"goal_{index:03d}": index + 1 for index in range(100)}
    in_use.update({f"other{index:03d}": 500 + index for index in range(40)})

    pool = category_counts.candidates(["goal"], in_use)

    assert len(pool) == category_counts.POOL_CAP == 64
    # Spelling first, by vault count then key; the most used fill only what spelling leaves.
    assert [candidate.source for candidate in pool] == [category_counts.SPELLING] * 64
    assert pool[0].key == "goal_099"


def test_an_asked_category_is_never_a_candidate_and_ties_would_come_first() -> None:
    """Catches the asked word suggested back, and an order that breaks when ties join."""
    pool = category_counts.candidates(["goal"], {"goal": 9, "goal_x": 2, "aim": 7}, ties=["target"])

    assert [(candidate.key, candidate.source) for candidate in pool] == [
        ("target", category_counts.TIE), ("goal_x", category_counts.SPELLING), ("aim", category_counts.USE),
    ]


# --- The save tools' category text (D8) ------------------------------------------------------


def _save_text() -> str:
    from evermatter import public_tools

    return public_tools.AddObservation.model_fields["category"].description


def test_the_save_text_lists_every_core_category_and_says_when_to_list_two() -> None:
    """Catches a category list written into code that drifts from the shipped pack."""
    from evermatter import public_tools
    from evermatter.vocabulary import registry

    text = _save_text()

    for entry in registry.pack_entries("categories.yaml"):
        assert entry.key in text
    assert "list the two keys, primary first" in text
    assert "goal (has an end; a lasting direction is not a goal)" in text
    assert public_tools.EditNote.model_fields["category"].description == "Omit to keep categories. " + text


def test_a_pack_line_changes_the_save_text_with_no_code_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches contrast wording that sits in code instead of the shipped pack."""
    from evermatter import public_tools, semantic_language_registry
    from evermatter.vocabulary import registry

    shipped = registry.pack_text("categories.yaml")
    edited = shipped.replace(
        'contrast: "has an end; a lasting direction is not a goal"', 'contrast: "a target with an end"'
    )
    assert edited != shipped

    def clear() -> None:
        registry.pack_entries.cache_clear()
        semantic_language_registry._core_categories.cache_clear()
        semantic_language_registry.core_registry.cache_clear()

    real_pack_text = registry.pack_text
    monkeypatch.setattr(
        registry, "pack_text", lambda name: edited if name == "categories.yaml" else real_pack_text(name)
    )
    clear()
    try:
        assert "goal (a target with an end)" in public_tools.category_help()
    finally:
        monkeypatch.undo()
        clear()
    assert "goal (has an end; a lasting direction is not a goal)" in public_tools.category_help()


def test_a_vault_overlay_contrast_is_not_read_and_vault_keys_stay_out_of_the_text(tmp_path: Path) -> None:
    """Catches an overlay field an older release would reject after a rollback, and a vault's own
    category leaking into the shared tool text."""
    from evermatter import public_tools, semantic_language_registry

    overlay = semantic_language_registry.registry_path(tmp_path)
    overlay.parent.mkdir(parents=True, exist_ok=True)
    overlay.write_text(
        "schema_version: 1\ncategories:\n  oven_rule:\n    description: A rule for the oven\n"
        "    contrast: not a recipe\nkinds: {}\n",
        encoding="utf-8",
    )

    loaded = semantic_language_registry.load_registry(tmp_path)

    # The overlay loader is unchanged: it reports the field as unknown and keeps the rest of the entry.
    assert [(finding.code, finding.path) for finding in loaded.findings] == [
        ("unknown_field", "categories.oven_rule.contrast")
    ]
    assert loaded.categories["oven_rule"].contrast is None
    assert "oven_rule" not in public_tools.category_help()
    assert "not a recipe" not in public_tools.category_help()


# --- Parity fixtures (task 4.2): the replies another engine must give byte for byte --------------

PARITY = Path(__file__).parent / "fixtures" / "near_categories"
_PINNED_FIELDS = ("user_summary", "total", "total_exact", "near_categories")


def _pinned(reply: dict) -> dict:
    if "categories_in_use" in reply:
        # A list reply carries no hits: every field is pinned.
        return reply
    shown = {field: reply[field] for field in _PINNED_FIELDS if field in reply}
    shown["hit_count"] = len(reply["hits"])
    return shown


@needs_fts5
@pytest.mark.parametrize("case", ["short_exact_reply", "project_scoped_reply", "category_list_reply"])
def test_a_parity_reply_matches_its_fixture(tmp_path: Path, case: str) -> None:
    """Catches any change to the near reply's bytes that the other engine would not make with it."""
    fixture = json.loads((PARITY / f"{case}.json").read_text(encoding="utf-8"))
    vault = _vault(tmp_path, {name: tuple(page) for name, page in fixture["vault"].items()})

    reply = _search(vault, **fixture["request"])

    assert json.dumps(_pinned(reply), ensure_ascii=False, sort_keys=True) == json.dumps(
        fixture["reply"], ensure_ascii=False, sort_keys=True
    )


def test_the_save_text_matches_its_parity_fixture() -> None:
    """Catches a save tool text that changes in one engine only."""
    fixture = json.loads((PARITY / "save_tool_text.json").read_text(encoding="utf-8"))

    assert _save_text() == fixture["category"]
