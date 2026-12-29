"""A short category search names the categories in use near the asked one, an agent can list the categories
in use, and the save tools tell close categories apart.

Pins OpenSpec change ``name-near-categories-and-list-signals``: the near categories of a search through
``options.categories`` that finds fewer than three units (D1, D2), ``options.list_categories`` (D7), and the
save tools' category text (D8). Every count is a store count on the read of the same request's complete
list, with only its categories changed, so it falls within its filters, scope and caller.
"""

from __future__ import annotations

import json
import time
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


def _vault(tmp_path: Path, pages: dict[str, tuple[str, int, str | None]], *, graph: bool = True) -> Path:
    """A vault of pages named by key, each `(category, statements, project)`; the graph rows are built unless
    `graph` is false."""
    from conftest import initialize_vault_state_offline

    vault = tmp_path / "vault"
    vault.mkdir()
    initialize_vault_state_offline(vault, source="near categories fixture")
    for day, (name, (category, count, project)) in enumerate(sorted(pages.items()), start=1):
        _page(vault, name, _statements(category, count, name.replace("-", "")), project=project, day=day)
    _refresh(vault, graph=graph)
    return vault


def _refresh(vault: Path, *, graph: bool = True) -> None:
    paths = sorted(vault.rglob("*.md"))
    entries = [(str(path), freshness.stat_signature(path)) for path in paths]
    freshness.seed(vault, "kb", entries)
    freshness.seed(vault, "vault", entries)
    lexstore.ensure_fresh(vault)
    if graph:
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
def test_a_related_word_is_named_first(tmp_path: Path) -> None:
    """Catches a tie that the owner accepted but near categories ignore: `aim` is related to `goal`, so it
    comes before the close spelling, says why, and the first line says how to widen the search."""
    from test_category_ties import propose_and_accept

    vault = _goal_vault(tmp_path)
    propose_and_accept(vault, {"aim-goal": ("related", "aim", "goal")})

    reply = _search(vault, query="", categories=["goal"])

    assert reply["hits"] == []
    assert reply["near_categories"][:2] == [
        {"category": "aim", "count": 12, "why": "related to goal"},
        {"category": "shop_goal", "count": 3, "why": "spelled like goal"},
    ]
    assert reply["user_summary"] == (
        "Found no matches. Categories in use near goal: aim (12), shop_goal (3), rule (4). "
        "To include the tied categories, search again with widen_categories."
    )


@needs_fts5
def test_a_proposed_tie_names_no_near_category(tmp_path: Path) -> None:
    """Catches a tie that no review accepted reaching a reply through near categories."""
    from test_category_ties import save_ties, tie

    vault = _goal_vault(tmp_path)
    save_ties(vault, {"aim-goal": tie("related", "aim", "goal")})

    reply = _search(vault, query="", categories=["goal"])

    assert reply["near_categories"][:2] == [
        {"category": "shop_goal", "count": 3, "why": "spelled like goal"},
        {"category": "aim", "count": 12, "why": "often used"},
    ]
    assert "widen_categories" not in reply["user_summary"]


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
def test_a_search_with_three_matches_is_byte_for_byte_the_reply_before_this_change(tmp_path: Path) -> None:
    """Catches a search that found enough getting suggestions, or any other change to its reply. The fixture
    is the reply of the tree before this change, so it cannot share a defect with the change."""
    base = json.loads((PARITY / "three_match_base_reply.json").read_text(encoding="utf-8"))
    vault = _vault(tmp_path, {name: tuple(page) for name, page in base["vault"].items()})

    reply = _search(vault, **base["request"])

    assert reply["user_summary"] == "Found 3 matches."
    assert json.dumps(reply, ensure_ascii=False, sort_keys=True) == json.dumps(
        base["reply"], ensure_ascii=False, sort_keys=True
    )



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
    """Catches a read of every unit on every short search, and a cached list that outlives a write."""
    vault = _goal_vault(tmp_path)
    reads: list[bool] = []
    real_labels = lexstore.LexicalStore.unit_category_labels

    def counted_labels(self: Any, *args: Any, **kwargs: Any) -> Any:
        result = real_labels(self, *args, **kwargs)
        reads.append(result.value is not None and result.value[1] is not None)
        return result

    monkeypatch.setattr(lexstore.LexicalStore, "unit_category_labels", counted_labels)

    first = _search(vault, query="", categories=["goal"])
    second = _search(vault, query="", categories=["goal"])
    assert reads == [True, False]
    assert first["near_categories"] == second["near_categories"]

    _page(vault, "more-shop-goals", _statements("shop_goal", 2, "moreshopgoals"), day=20)
    _refresh(vault)
    third = _search(vault, query="", categories=["goal"])

    assert reads == [True, False, True]
    assert third["near_categories"][0] == {"category": "shop_goal", "count": 5, "why": "spelled like goal"}


@needs_fts5
def test_the_categories_in_use_keep_open_keys_and_leave_the_registered_usage_counts_unchanged(
    tmp_path: Path,
) -> None:
    """Catches an open category missing from the categories in use, or the registry's own usage counts
    gaining it."""
    from evermatter import semantic_language_registry
    from evermatter.vocabulary import registry, usage

    vault = _vault(tmp_path, {"aims": ("aim", 4, None), "decisions": ("decision", 2, None)})
    snapshot = registry.load(semantic_language_registry.CATEGORY_SPEC, vault)

    with library_scope():
        registered = usage.categories(vault, snapshot)
        in_use = usage.categories_in_use(vault, snapshot)

    assert dict(registered.counts) == {"decision": 2}
    assert dict(in_use.counts) == {"aim": 4, "decision": 2}


@needs_fts5
def test_a_fresh_process_names_near_categories_on_its_first_search(tmp_path: Path) -> None:
    """Catches a first search after a start that says the near categories are unavailable because the graph
    is not proven yet: the vault here has no graph at all, and the search runs in a new process."""
    import os
    import subprocess
    import sys

    vault = _vault(tmp_path, {
        "aims": ("aim", 12, None), "shop-goals": ("shop_goal", 3, None), "rules": ("rule", 4, None),
    }, graph=False)
    first_search = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from evermatter import category_counts, commands\n"
        # A new process on a busy machine is slow, and the counts' clock is not what this test asks about.
        "category_counts.COUNT_SECONDS = 60\n"
        "reply = commands.op_ask_memory(Path(sys.argv[1]), query='', categories=['goal'], scope='kb-only',"
        " mode='keyword', graph=False)\n"
        "print(json.dumps([reply['user_summary'], reply.get('near_categories'), reply.get('diagnostics')]))\n"
    )

    run = subprocess.run(
        [sys.executable, "-c", first_search, str(vault)],
        capture_output=True, text=True, env=dict(os.environ), timeout=120, check=True,
    )

    summary, near, diagnostics = json.loads(run.stdout.strip().splitlines()[-1])
    assert summary == "Found no matches. Categories in use near goal: shop_goal (3), aim (12), rule (4)."
    assert near[0] == {"category": "shop_goal", "count": 3, "why": "spelled like goal"}
    assert diagnostics is None


def _scaffold_vault(tmp_path: Path) -> Path:
    """The goal vault whose notes keep their statements under an `Observations` heading, with an index page
    of count and activity headings, as the scaffold writes them."""
    vault = _goal_vault(tmp_path)
    for index in range(3):
        _page(vault, f"observed-{index}", [
            "## Observations", "", f"- [aim] observed aim {index} ^observedaim{index}",
        ], day=10 + index)
    _page(vault, "index", [
        "## By type", "", "- Notes: 6", "", "## Counts", "", "- Notes: 6", "",
        "## Recent activity", "", "- 2026-06-30 note | Added the observed notes.",
    ], day=20)
    _refresh(vault)
    return vault


@needs_fts5
def test_a_vault_with_scaffold_headings_never_offers_them_as_categories(tmp_path: Path) -> None:
    """Catches heading labels that no statement carries, such as `observations` once per note with that
    heading, coming back as near categories and in the list."""
    vault = _scaffold_vault(tmp_path)

    near = _search(vault, query="", categories=["goal"])
    listed = _search(vault, query="", list_categories=True)

    assert near["near_categories"] == [
        {"category": "shop_goal", "count": 3, "why": "spelled like goal"},
        {"category": "aim", "count": 15, "why": "often used"},
        {"category": "rule", "count": 4, "why": "often used"},
    ]
    assert listed["categories_in_use"] == [
        {"category": "aim", "count": 15}, {"category": "rule", "count": 4}, {"category": "shop_goal", "count": 3},
    ]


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


def _slow_counts(monkeypatch: pytest.MonkeyPatch, *, cap: float, each: float) -> list[str]:
    """Each store count takes `each` seconds on a counts' clock of `cap`; returns the keys counted."""
    monkeypatch.setattr(category_counts, "COUNT_SECONDS", cap)
    counted: list[str] = []
    real = lexstore.search_semantic_units_result

    def slow(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("clause_counts") is None:
            return real(*args, **kwargs)
        keep = kwargs["keep_counting"]

        def keep_counting() -> bool:
            time.sleep(each)
            return keep()

        result = real(*args, **{**kwargs, "keep_counting": keep_counting})
        counted.extend(kwargs["counts_out"])
        return result

    monkeypatch.setattr(lexstore, "search_semantic_units_result", slow)
    return counted


@needs_fts5
def test_a_deadline_in_the_middle_of_the_counts_keeps_what_was_counted_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches counts that overrun their clock, a request with no bound budget counting without one, and
    candidates left out without a word when the clock stops the counts part way."""
    vault = _goal_vault(tmp_path)
    # No budget is bound, as over REST and the command line: the counts' own clock stops them after one count.
    counted = _slow_counts(monkeypatch, cap=5.0, each=3.0)

    started = time.monotonic()
    reply = _search(vault, query="", categories=["goal"])

    assert time.monotonic() - started < 20
    assert counted == ["shop_goal"]
    assert reply["near_categories"] == [
        {"category": "shop_goal", "count": 3, "why": "spelled like goal"},
        {"category": "aim", "count": None, "why": "often used"},
        {"category": "rule", "count": None, "why": "often used"},
    ]
    assert reply["user_summary"] == (
        "Found no matches. Categories in use near goal: shop_goal (3), aim, rule."
        " The ones without a number were not counted in this search."
    )
    assert "near_categories_skipped_for_time" in reply["diagnostics"]


@needs_fts5
@pytest.mark.parametrize("listing", [False, True])
def test_a_search_whose_counts_the_clock_stopped_is_marked_as_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listing: bool
) -> None:
    """Defect: the read engine counts without this clock, so its fuller reply looked wrong, and a right search command
    could be taken away from it."""
    from evermatter import read_door

    vault = _goal_vault(tmp_path)
    asked = {"list_categories": True} if listing else {"categories": ["goal"]}

    def marks() -> list[str]:
        token = read_door._LEFT.set([])
        try:
            _search(vault, query="", **asked)
            return read_door._LEFT.get()
        finally:
            read_door._LEFT.reset(token)

    cut = read_door.mark({"kind": read_door.CUT_COUNTS})
    assert cut not in marks(), "control: a whole count is a measure"
    # The clock stops the counts part way, after the inventory.
    counted = _slow_counts(monkeypatch, cap=5.0, each=3.0)
    assert cut in marks()
    assert counted
    # It leaves no time for the inventory either.
    monkeypatch.setattr(category_counts, "COUNT_SECONDS", 0.0)
    assert cut in marks()
    assert read_door.mark({"kind": read_door.CUT_SEARCH}) not in marks(), "the hits are whole, and a shadow judges them"


@needs_fts5
def test_the_counts_leave_the_reply_its_delivery_reserve(tmp_path: Path) -> None:
    """Catches counts that spend the time the reply needs to reach the agent."""
    from evermatter import request_budget

    vault = _goal_vault(tmp_path)
    # Less than a stage reserve is left once the delivery reserve is kept back: the counts do not start.
    token = request_budget.set_current(
        request_budget.RequestBudget(seconds=request_budget.DELIVERY_RESERVE_SECONDS + 0.9)
    )
    try:
        reply = _search(vault, query="", categories=["goal"])
    finally:
        request_budget.reset_current(token)

    assert "near_categories" not in reply
    assert reply["user_summary"] == "Found no matches."
    assert "near_categories_skipped_for_time" in reply["diagnostics"]


@needs_fts5
@pytest.mark.parametrize("listing", [False, True])
def test_inventory_and_counts_share_one_deadline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listing: bool) -> None:
    from evermatter import request_budget
    from evermatter.vocabulary import usage

    vault = _goal_vault(tmp_path)
    real_inventory = usage.categories_in_use
    now = 100.0
    monkeypatch.setattr(request_budget.time, "monotonic", lambda: now)

    def inventory(*args: Any, **kwargs: Any) -> Any:
        nonlocal now
        found = real_inventory(*args, **kwargs)
        now += 1.25
        return found

    real_search = lexstore.search_semantic_units_result
    remaining = []

    def counts(*args: Any, **kwargs: Any) -> Any:
        if kwargs.get("clause_counts") is not None:
            remaining.append(request_budget.current().remaining())
        return real_search(*args, **kwargs)

    monkeypatch.setattr(usage, "categories_in_use", inventory)
    monkeypatch.setattr(lexstore, "search_semantic_units_result", counts)

    if listing:
        _search(vault, query="", list_categories=True)
    else:
        _search(vault, query="", categories=["goal"])

    assert remaining == [0.25]


@needs_fts5
def test_a_search_with_query_text_names_near_categories_without_counts(tmp_path: Path) -> None:
    """Catches a ranked search paying for counts the store cannot give it, or names that read as counted."""
    vault = _goal_vault(tmp_path)

    reply = _search(vault, query="statement", categories=["goal"])

    assert reply["near_categories"] == [
        {"category": "shop_goal", "count": None, "why": "spelled like goal"},
        {"category": "aim", "count": None, "why": "often used"},
        {"category": "rule", "count": None, "why": "often used"},
    ]
    assert reply["user_summary"] == (
        "Found no matches. Categories in use near goal: shop_goal, aim, rule. They were not counted in this search."
    )
    assert "near_categories_not_counted" in reply["diagnostics"]


@needs_fts5
def test_a_tied_category_loses_its_suggestion_when_its_last_statement_is_removed(tmp_path: Path) -> None:
    from test_category_ties import propose_and_accept

    vault = _goal_vault(tmp_path)
    propose_and_accept(vault, {"aim-goal": ("related", "aim", "goal")})
    (vault / "Knowledge Base" / "Notes" / "aims.md").unlink()
    _refresh(vault)

    reply = _search(vault, query="missing", categories=["goal"])

    assert [entry["category"] for entry in reply["near_categories"]] == ["shop_goal", "rule"]
    assert "widen_categories" not in reply["user_summary"]


def _log_vault(tmp_path: Path) -> Path:
    """The goal vault with an activity log whose dated headings the category parser refuses."""
    vault = _goal_vault(tmp_path)
    log = vault / "Knowledge Base" / "log.md"
    log.write_text(
        "# Activity log\n\n## [2026-05-08] note | Notes/Research/engine-architecture\n\nA note was filed.\n\n"
        "## [2026-05-09] add | Sources/sessions/design\n\nA source was added.\n",
        encoding="utf-8",
    )
    _refresh(vault)
    return vault


@needs_fts5
def test_a_dated_log_heading_is_never_a_category_in_use(tmp_path: Path) -> None:
    """Catches a stored heading label that no search can name joining the counts, which made a valid empty
    search and the list fail with an invalid filter value."""
    from evermatter import semantic_language_registry
    from evermatter.vocabulary import registry, usage

    vault = _log_vault(tmp_path)
    snapshot = registry.load(semantic_language_registry.CATEGORY_SPEC, vault)

    with library_scope():
        in_use = usage.categories_in_use(vault, snapshot)
    near = _search(vault, query="", categories=["note"])
    listed = _search(vault, query="", list_categories=True)

    assert dict(in_use.counts) == {"aim": 12, "rule": 4, "shop_goal": 3}
    assert near["user_summary"].startswith("Found no matches. Categories in use near note: ")
    assert listed["categories_in_use"] == [
        {"category": "aim", "count": 12}, {"category": "rule", "count": 4}, {"category": "shop_goal", "count": 3},
    ]


def test_a_count_the_store_cannot_plan_is_unavailable_not_an_error() -> None:
    """Catches a category the store cannot plan failing the whole search instead of leaving the counts out."""
    from evermatter import structured_filters

    def refuses(clause_sets: Any, keep_counting: Any) -> dict[str, int]:
        raise structured_filters.FilterError(
            "INVALID_FILTER_VALUE", "$.shortcuts.categories[0]", "not a category",
            expected="a category", remediation="Name a category.",
        )

    outcome = category_counts.count(category_counts.Store(refuses), ["aim"])

    assert outcome == category_counts.Outcome(missing=category_counts.UNAVAILABLE)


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
        " 1 category less used in the vault was not counted; name them in categories to count them."
    )


@needs_fts5
def test_an_empty_counted_pool_does_not_claim_the_scope_is_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    vault = _vault(tmp_path, {
        "shop-aims": ("aim", 1, "shop"),
        "goals": ("goal", 2, "yard"),
        "rules": ("rule", 2, "yard"),
    })
    monkeypatch.setattr(category_counts, "POOL_CAP", 2)

    reply = _search(vault, query="", projects=["shop"], list_categories=True)

    assert reply == {
        "user_summary": (
            "None of the most used categories in the vault is used in this scope."
            " 1 category less used in the vault was not counted; name them in categories to count them."
        ),
        "categories_in_use": [],
        "categories_beyond_pool": 1,
        "categories_not_counted": 0,
    }
    named = _search(vault, query="", categories=["aim"], projects=["shop"], list_categories=True)
    assert named["categories_in_use"] == [{"category": "aim", "count": 1}]


@needs_fts5
def test_a_list_that_names_categories_counts_those_within_the_request(tmp_path: Path) -> None:
    """Catches named categories lost to the most-used pool, or counted outside the scope."""
    vault = _shop_vault(tmp_path)

    reply = _search(vault, query="", categories=["aim", "rule"], projects=["shop"], list_categories=True)

    assert reply["categories_in_use"] == [{"category": "aim", "count": 2}]
    assert reply["categories_beyond_pool"] == 0


@needs_fts5
def test_a_list_stopped_part_way_says_how_many_categories_were_not_counted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a list that overruns its clock, or a cut list that reads as every category in use."""
    vault = _shop_vault(tmp_path)
    counted = _slow_counts(monkeypatch, cap=5.0, each=3.0)

    reply = _search(vault, query="", list_categories=True)

    assert counted == ["goal"]
    assert reply == {
        "user_summary": "Found 1 category in use: goal (9). The time ran out before 2 more were counted.",
        "categories_in_use": [{"category": "goal", "count": 9}],
        "categories_beyond_pool": 0,
        "categories_not_counted": 2,
        "diagnostics": ["categories_in_use_skipped_for_time"],
    }


@needs_fts5
def test_a_list_whose_in_use_categories_cannot_be_read_says_nothing_is_known(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches unknown numbers reported as 0 when the store cannot say which categories are in use."""
    from evermatter.vocabulary import usage

    vault = _shop_vault(tmp_path)
    monkeypatch.setattr(usage, "categories_in_use", lambda *args, **kwargs: usage.Usage(False))

    reply = _search(vault, query="", list_categories=True)

    assert reply == {
        "user_summary": "The categories in use cannot be counted just now.",
        "categories_in_use": [],
        "categories_beyond_pool": None,
        "categories_not_counted": None,
        "diagnostics": ["categories_in_use_unavailable"],
    }


@needs_fts5
def test_a_list_refuses_more_named_categories_than_it_counts_and_names_that_are_not_categories(
    tmp_path: Path,
) -> None:
    """Catches named categories cut silently at the bound, and a list of no valid names that reads as a vault
    with no categories in use."""
    from evermatter.cli_ops import OpError

    vault = _shop_vault(tmp_path)
    too_many = [f"aim_{index}" for index in range(category_counts.POOL_CAP + 1)]

    with pytest.raises(OpError, match="at most 64 named categories") as refused:
        _search(vault, query="", categories=too_many, list_categories=True)
    assert refused.value.code == "INVALID_ARGUMENT"
    with pytest.raises(OpError, match="None of the named categories") as unnamed:
        _search(vault, query="", categories=["  "], list_categories=True)
    assert unnamed.value.code == "INVALID_ARGUMENT"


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


def test_an_asked_category_is_never_a_candidate_and_ties_come_first() -> None:
    """Catches the asked word suggested back, and an order that breaks when ties join."""
    pool = category_counts.candidates(
        ["goal"], {"goal": 9, "goal_x": 2, "aim": 7, "target": 1}, ties={"target": "a kind of goal"},
    )

    assert [(candidate.key, candidate.source) for candidate in pool] == [
        ("target", category_counts.TIE), ("goal_x", category_counts.SPELLING), ("aim", category_counts.USE),
    ]
    assert category_counts.near(pool, {"target": 1})[0] == {"category": "target", "count": 1, "why": "a kind of goal"}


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
    # A stated fact with a limit drawn from it got only `constraint` in the capture run (task 3.1).
    for key in ("fact", "constraint"):
        assert f"{key} (a line that states a fact and draws a limit from it lists fact then constraint)" in text
    assert public_tools.EditNote.model_fields["category"].description == (
        "Omit to keep categories. Choose keys as add_observation's category says."
    )


def test_a_pack_line_changes_the_save_text_with_no_code_change(monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches contrast wording that sits in code instead of the shipped pack."""
    from evermatter import public_tools, semantic_language_registry
    from evermatter.vocabulary import registry

    shipped = registry.pack_text("categories.yaml")
    edited = shipped.replace(
        'contrast: "has an end; a lasting direction is not a goal"', 'contrast: "a target with an end"'
    ).replace('contrast: "a line that states a fact and draws a limit from it lists fact then constraint"',
              'contrast: "both keys when a limit follows from a fact"')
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
        assert "constraint (both keys when a limit follows from a fact)" in public_tools.category_help()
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
