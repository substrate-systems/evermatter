"""The rules in force on the pages a turn reached reach the agent, with the rule each one replaced and every state visible."""

import asyncio
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
import test_governance_bridges as bridges
from test_activate_context_maps import _activate
from test_context_catalogue import _built, _page, _write
from test_context_views import OWNER
from test_governance_egress import _external
from test_recorded_positions import _withhold_beside
from test_working_set_withheld_twins import _withhold

from evermatter import (
    activation_conventions,
    lexstore,
    recall_summary,
    request_budget,
    served_context,
    session_units,
    standing_rules,
    unit_corrections,
    working_set,
    working_set_currency,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import egress, principal

TURN = "Which glaze firing schedule suits the kiln this week?"
EARLIER = "The kiln fires glaze loads on weekdays only"
LATER = "The kiln fires glaze loads on any day with a sitter present."
UNDATED = "Bisque loads candle overnight"
# One page the turn reaches directly: a dated rule, the rule that replaced it, and an undated compact rule.
SCHEDULE = (
    "Glaze firing schedule for the kiln.\n\n"
    f"- [constraint] {EARLIER} (2026-03-01) ^weekdays\n\n"
    f"- [decision] {UNDATED}\n\n"
    f"## Constraint\n- id: weekends\n- relations: supersedes: [[#weekdays]]\n\n{LATER}\n"
)


def _schedule(vault: Path, body: str = SCHEDULE) -> str:
    return _page(vault, "glaze-firing-schedule", body=body)


def _ready(vault: Path) -> None:
    _built(vault).close()
    lexstore.ensure_fresh(vault)


def _recall_over_mcp(monkeypatch: pytest.MonkeyPatch, turn: str = TURN, caller: Any = None) -> dict[str, Any]:
    """`activate_context` through the built MCP server's handler, with its default compact reply."""
    from evermatter import server as server_module

    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_RELEVANCE_CHECK", "EVERMATTER_DISABLE_FILE_WATCHER"):
        monkeypatch.setenv(name, "1")
    mcp = server_module.build_server(require_auth=False)
    with principal.request_scope(caller or principal.owner_principal(surface="mcp")):
        result = asyncio.run(mcp.call_tool("activate_context", {"turn": turn}, run_middleware=False))
    payload = result.structured_content
    if isinstance(payload, dict):
        return payload.get("result", payload) if set(payload) == {"result"} else payload
    return json.loads(result.content[0].text)


@pytest.fixture(autouse=True)
def _roomy_replacement_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    # Which rules and positions a recall serves is under test here, not how fast: see `test_domain_profiles`.
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)


@pytest.fixture
def maps(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    return monkeypatch


def _after_compile(monkeypatch: pytest.MonkeyPatch, change) -> None:
    """Run `change` once the block is compiled and before terminal egress decides it, as a policy edit could."""
    compile_block = standing_rules.compile_block

    def compile_then_change(*args, **kwargs):
        block = compile_block(*args, **kwargs)
        change()
        return block

    monkeypatch.setattr(standing_rules, "compile_block", compile_then_change)


# --------------------------------------------------------------------------- #
# The default compact reply
# --------------------------------------------------------------------------- #


def test_a_settling_rule_reaches_the_agent_with_the_rule_it_replaced(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """The agent re-asked a question a page had settled: no recall block carried the page's decision lines."""
    page = _schedule(vault)
    _ready(vault)

    reply = _recall_over_mcp(maps)

    block = reply["standing_rules"]
    assert next(iter(block)) == "about"
    assert block["about"] == standing_rules.ABOUT
    assert (block["state"], block["supersession"]) == ("ready", "checked")
    first, undated = block["items"]
    assert first == {
        "text": LATER, "ref": f"{first['ref'].partition('#')[0]}#weekends", "title": "glaze-firing-schedule",
        "page_ref": page, "shares_turn_terms": True,
        "replaced": {"text": EARLIER, "date": "2026-03-01", "ref": f"{first['ref'].partition('#')[0]}#weekdays"},
    }
    assert first["ref"].endswith("/glaze-firing-schedule.md#weekends")
    # A compact unit with no authored date carries no `date`, not the page's.
    assert undated["text"] == UNDATED
    assert "date" not in undated
    assert undated["replaced"] is None


def test_a_rule_reaches_the_agent_with_its_exception(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A rule written with its exception in brackets at the end reached the agent as a rule without one."""
    rule = "The kiln fires glaze loads on weekdays only (except a commission due on a Monday)"
    _schedule(vault, f"Glaze firing schedule for the kiln.\n\n- [constraint] {rule} ^weekdays\n")
    _ready(vault)

    packet = _activate(vault, turn=TURN, max_chars=8000)

    [item] = packet["standing_rules"]["items"]
    assert item["text"] == rule
    assert "date" not in item


def test_the_words_of_an_exception_are_not_the_rules_own_words(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """Whether a rule shares the turn's words is read from its sentence, as before its brackets were served."""
    rule = "Bisque loads candle overnight (except before a glaze firing schedule change)"
    _schedule(vault, f"Glaze firing schedule for the kiln.\n\n- [decision] {rule} ^bisque\n")
    _ready(vault)

    packet = _activate(vault, turn=TURN, max_chars=8000)

    [item] = packet["standing_rules"]["items"]
    assert (item["text"], item["shares_turn_terms"]) == (rule, False)


def test_the_words_of_an_exception_do_not_rank_a_rule(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A rule that shares the turn's words only in its brackets or its tags took the first place of one about the turn."""
    _schedule(vault, "Glaze firing schedule for the kiln.\n\n"
                     "- [constraint] The kiln takes one load a day ^one-load\n"
                     "- [decision] Bisque loads candle overnight (except before a glaze firing schedule change) ^bisque\n"
                     "- [decision] Vent the back room first #glaze #firing #schedule ^vent\n")
    _ready(vault)

    packet = _activate(vault, turn=TURN, max_chars=8000)

    items = packet["standing_rules"]["items"]
    assert [item["shares_turn_terms"] for item in items] == [True, False, False]
    assert items[0]["text"] == "The kiln takes one load a day"


def test_a_deadline_that_cuts_task_discovery_still_serves_the_slices_rule(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A slow turn lost the task context to the deadline, and with it every recorded decision of the page it reached."""
    _schedule(vault)
    _ready(vault)
    exhausted = working_set.budget_exhausted
    maps.setattr(
        working_set, "budget_exhausted",
        lambda stage, *a, **k: stage == "working_set.task_context" or exhausted(stage, *a, **k),
    )

    reply = _recall_over_mcp(maps)

    # Discovery found the deadline spent and served no task lead.
    assert reply["task_context"]["candidates"] == []
    assert reply["standing_rules"]["state"] == "ready"
    assert [item["text"] for item in reply["standing_rules"]["items"]] == [LATER, UNDATED]


def test_a_rule_read_that_runs_out_of_time_costs_only_the_rules(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A read stopped at its time share must not stop the recall, or read as a page without rules."""
    _schedule(vault)
    _ready(vault)

    admit = session_units.admit

    def out_of_time(*args, with_pairs=False, **kwargs):
        if with_pairs:  # only the rules ask for each rule's predecessor
            raise request_budget.ReadBudgetExhausted()
        return admit(*args, with_pairs=with_pairs, **kwargs)

    maps.setattr(session_units, "admit", out_of_time)

    with request_budget.window(60):
        reply = _recall_over_mcp(maps)

    block = reply["standing_rules"]
    assert (block["state"], block["reason"], block["items"]) == ("unavailable", "budget", [])
    assert reply["turn_slice"]["items"]


def test_an_empty_turn_still_carries_an_empty_block(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """The session fetch has no turn and no lead: the block says so rather than leaving the client to guess."""
    _schedule(vault)
    _ready(vault)

    reply = _recall_over_mcp(maps, turn="")

    assert reply["standing_rules"] == {
        "state": "empty", "supersession": "unchecked", "items": [], "overflow_refs": [], "omitted": 0,
    }


def test_currency_that_cannot_be_read_is_an_unavailable_block_the_limits_name(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A connector client dropped an unavailable block, so "could not check" read the same as "no rule"."""
    _schedule(vault)
    _ready(vault)

    def write_landed(*args, **kwargs):
        raise working_set_currency.CurrencyUnavailable("a write landed while the units were read")

    maps.setattr(working_set_currency, "annotate", write_landed)

    reply = _recall_over_mcp(maps)

    block = reply["standing_rules"]
    assert (block["state"], block["reason"], block["items"]) == ("unavailable", "currency", [])
    # The framing tells the agent that rules may exist that are not shown.
    assert block["about"] == standing_rules.ABOUT
    assert "partial or unavailable, say that rules may exist that are not shown" in block["about"]
    assert any("rules in force" in line for line in reply["limits"]), reply["limits"]


def test_a_budget_of_zero_turns_the_block_off_and_says_so(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """An operator who sets the budget to 0 turned the check off; serving rules anyway, or "no rule", misleads."""
    _schedule(vault)
    _write(vault, "Knowledge Base/_Schema/activation-conventions.yaml", "schema_version: 1\nbudgets:\n  standing_rules_max_chars: 0\n")
    _ready(vault)

    reply = _recall_over_mcp(maps)

    block = reply["standing_rules"]
    assert (block["state"], block["reason"], block["items"]) == ("unavailable", "disabled", [])
    assert recall_summary._LIMIT_RULES_OFF in reply["limits"]


def test_a_fault_in_the_block_leaves_the_slice_and_the_recall_unchanged(vault: Path, maps: pytest.MonkeyPatch) -> None:
    _schedule(vault)
    _ready(vault)
    served = _recall_over_mcp(maps)

    def fault(*args, **kwargs):
        raise RuntimeError("injected")

    maps.setattr(standing_rules, "_compile", fault)
    faulted = _recall_over_mcp(maps)

    assert (faulted["standing_rules"]["state"], faulted["standing_rules"]["reason"]) == ("unavailable", "failed")
    assert faulted["standing_rules"]["items"] == []
    assert faulted["abstained"] is False
    assert faulted["turn_slice"] == served["turn_slice"]


def test_load_that_leaves_replacement_unproven_does_not_hide_the_rule(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """The bounded cross-page walk ran out under load; raising there would have served no rule at all."""
    _schedule(vault)
    _ready(vault)
    maps.setattr(unit_corrections, "replaced_units", lambda *a, **k: None)

    block = _recall_over_mcp(maps)["standing_rules"]

    assert (block["state"], block["supersession"], block["reason"]) == ("ready", "unchecked", "replacement_unproven")
    assert [item["text"] for item in block["items"]] == [LATER, UNDATED]


def test_a_turned_off_slice_is_named_as_turned_off_not_unreadable(vault: Path, maps: pytest.MonkeyPatch) -> None:
    _schedule(vault)
    _ready(vault)
    maps.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")

    reply = _recall_over_mcp(maps)

    block = reply["standing_rules"]
    assert (block["state"], block["reason"]) == ("unavailable", "slice_off")
    assert recall_summary._LIMIT_RULES_OFF in reply["limits"]  # noqa: SLF001
    assert not any("rules in force" in line and "could not" in line for line in reply["limits"])


def test_a_second_category_can_supply_a_rule_or_reserve_it_for_positions(vault: Path, maps: pytest.MonkeyPatch) -> None:
    rule = "Glaze firing stops during maintenance."
    mine = "I prefer a slow glaze cool after every firing."
    _schedule(vault, f"- [fact, constraint] {rule}\n- [decision, preference] {mine}\n")
    _ready(vault)
    maps.setattr(request_budget, "ACTIVATION_DOOR_BUDGET_SECONDS", 120)

    reply = _activate(vault, turn=TURN, max_chars=8000)

    assert [item["text"] for item in reply["standing_rules"]["items"]] == [rule]
    assert mine in [item["text"] for item in reply["positions"]["items"]]


def test_a_unit_that_is_both_a_position_and_a_rule_is_framed_once_as_a_position(vault: Path, maps: pytest.MonkeyPatch) -> None:
    mine = "I prefer a slow glaze cool after every firing."
    _schedule(vault, SCHEDULE + f"\n## Decision\n- category: preference\n- id: mine\n\n{mine}\n")
    _ready(vault)
    # `positions` reads the task context's reach, which a loaded runner's 6 s budget can cut before it serves the page.
    maps.setattr(request_budget, "ACTIVATION_DOOR_BUDGET_SECONDS", 120)

    full = _activate(vault, turn=TURN, max_chars=8000)
    reply = _recall_over_mcp(maps)

    # Its kind is `decision`, which is standing; its category is `preference`, which is a position.
    assert mine in [item["text"] for item in full["positions"]["items"]]
    assert mine not in json.dumps(reply["standing_rules"])


def test_a_restricted_caller_sees_its_rule_as_unchecked_with_the_rule_it_replaced(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A guest's recall cannot walk replacements across pages it may not see; the block must say so, not look checked."""
    page = _schedule(vault)
    _withhold(vault, page, ceiling=egress.LEVEL_EXCERPT)
    _ready(vault)

    block = _recall_over_mcp(maps, caller=_external())["standing_rules"]

    # The excerpt bound holds the rule and the rule it replaced, so the guard passes with both.
    assert (block["state"], block["supersession"]) == ("ready", "unchecked")
    assert block["items"][0]["text"] == LATER
    assert block["items"][0]["replaced"]["text"] == EARLIER


# --------------------------------------------------------------------------- #
# Page text bounds and the terminal guard
# --------------------------------------------------------------------------- #


def test_a_predecessor_beyond_its_pages_text_bound_is_left_out_and_the_rule_kept(vault: Path, maps: pytest.MonkeyPatch) -> None:
    long_earlier = "The kiln fires glaze loads on weekdays only, after the shelf check. " * 8
    page = _schedule(vault, SCHEDULE.replace(EARLIER, long_earlier.strip()))
    _withhold(vault, page, ceiling=egress.LEVEL_EXCERPT)
    _ready(vault)

    block = _activate(vault, _external(), turn=TURN, max_chars=8000)["standing_rules"]

    assert len(long_earlier) + len(LATER) > egress.PAGE_EXCERPT_MAX > len(LATER)
    assert block["state"] == "ready"
    assert block["items"][0]["text"] == LATER
    assert block["items"][0]["replaced"] is None
    assert long_earlier.strip() not in json.dumps(block)


def test_a_page_hidden_between_compile_and_the_guard_names_nothing_of_it(vault: Path, maps: pytest.MonkeyPatch) -> None:
    page = _schedule(vault)
    _withhold(vault, page, ceiling=egress.LEVEL_FULL)
    _ready(vault)
    _after_compile(maps, lambda: _withhold(vault, page, ceiling=0))

    block = _activate(vault, _external(), turn=TURN, max_chars=8000)["standing_rules"]

    # A guard failure keeps the framing and what was checked, so the agent still says what may be missing.
    assert block == {
        "about": standing_rules.ABOUT, "state": "unavailable", "supersession": "unchecked", "reason": "guard",
        "items": [], "overflow_refs": [], "omitted": 0,
    }
    assert "glaze-firing-schedule" not in json.dumps(block)


@pytest.mark.parametrize(
    ("rule", "earlier"),
    [
        # No bound at compile, then an excerpt bound the rule alone exceeds.
        pytest.param("The kiln fires glaze loads on any day with a sitter present. " * 12, EARLIER, id="rule-exceeds"),
        # The rule alone still fits the new bound; the rule and the rule it replaced do not.
        pytest.param(
            "The kiln fires glaze loads on any day with a sitter present. " * 6,
            "The kiln fires glaze loads on weekdays only, after the shelf check. " * 5, id="predecessor-no-longer-fits",
        ),
    ],
)
def test_a_page_bound_tightened_after_compile_fails_the_guard(
    vault: Path, maps: pytest.MonkeyPatch, rule: str, earlier: str,
) -> None:
    page = _schedule(vault, SCHEDULE.replace(LATER, rule.strip()).replace(EARLIER, earlier.strip()))
    _withhold(vault, page, ceiling=egress.LEVEL_FULL)
    _ready(vault)
    _after_compile(maps, lambda: _withhold(vault, page, ceiling=egress.LEVEL_EXCERPT))

    block = _activate(vault, _external(), turn=TURN, max_chars=8000)["standing_rules"]

    assert len(rule.strip()) + len(earlier.strip()) > egress.PAGE_EXCERPT_MAX
    assert (block["state"], block["reason"], block["items"]) == ("unavailable", "guard", [])
    assert rule.strip() not in json.dumps(block)


def test_a_count_of_a_unit_hidden_after_compile_is_not_served(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """`more` still counted a unit the caller could no longer see, so it told that the unit exists."""
    shelf = _page(vault, "shelf-plan", body="Shelf plan.\n")
    page = _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [constraint] {EARLIER} ^weekdays\n\n- [finding] The sitter is away, see [[shelf-plan]] ^sitter\n\n"
        f"## Decision\n- id: weekends\n- relations: supersedes: [[#weekdays]], supersedes: [[#sitter]]\n\n{LATER}\n"
    ))
    _withhold(vault, page, ceiling=egress.LEVEL_EXCERPT)
    _ready(vault)

    def block() -> dict[str, Any]:
        return _activate(vault, _external(), turn=TURN, max_chars=8000)["standing_rules"]

    released = block()
    _after_compile(maps, lambda: _withhold_beside(vault, shelf))
    hidden_after_compile = block()

    assert released["items"][0]["replaced"]["more"] == 1
    assert (hidden_after_compile["state"], hidden_after_compile["reason"]) == ("unavailable", "guard")
    assert "items" not in hidden_after_compile or not hidden_after_compile["items"]


def test_the_page_a_rule_names_as_replaced_changes_nothing_of_the_block(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """One `supersedes` target on a missing or withheld page emptied the block, so a guest lost every rule and could
    tell a withheld page from a released one."""
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [constraint] {EARLIER} ^weekdays\n\n"
        f"## Decision\n- id: weekends\n- relations: supersedes: [[shelf-plan#^shelves]]\n\n{LATER}\n"
    ))

    def block() -> dict[str, Any]:
        _ready(vault)
        return _activate(vault, _external(), turn=TURN, max_chars=8000)["standing_rules"]

    missing = block()
    shelf = _page(vault, "shelf-plan", body="Shelf plan.\n\n- [decision] Shelves are washed before loading ^shelves\n")
    released = block()
    _withhold(vault, shelf, ceiling=0)
    withheld = block()

    assert sorted(item["text"] for item in missing["items"]) == sorted([EARLIER, LATER])
    assert missing == released == withheld


@pytest.mark.parametrize("source_title", ["Private source title", "Workload constraint"], ids=["in-a-line", "in-the-page-title"])
def test_a_released_bridge_serves_a_guest_no_line_that_could_name_its_source(
    vault: Path, maps: pytest.MonkeyPatch, source_title: str,
) -> None:
    """A guest may read an approved bridge with its source's name stripped, yet recall served its lines and title as authored."""
    from evermatter import context_views

    with principal.library_scope():
        bridges._write_bridge_fixture(
            vault, approval=True, review="2099-12-01", source_title=source_title,
            bridge_lede="The workload constraint for evening capacity.\n\n",
            bridge_padding=(
                f"- [decision] Evening capacity follows {source_title} ^titled\n"
                "- [preference] Evening capacity should grow in spring ^held\n\n"
            ),
        )
    open_page = _page(vault, "harbour-shifts", body="Harbour shifts.\n\n- [decision] Evening shifts end at ten ^ten\n")
    _ready(vault)
    turn = "What does the workload constraint say about evening capacity?"

    full = _activate(vault, _external(), turn=turn, max_chars=8000)
    compact = _recall_over_mcp(maps, turn=turn, caller=_external())

    assert [item["path"] for item in full["turn_slice"]["items"]] == [bridges.BRIDGE_PATH]
    for block in (full["standing_rules"], compact["standing_rules"]):
        assert (block["state"], block["items"], block["overflow_refs"], block["omitted"]) == ("empty", [], [], 0)
    # The positions, the stance and the domain profiles take their lines from this admission too.
    with principal.request_scope(_external()):
        caller = context_views.CallerView.current(vault, principal=_external())
        items, _basis = session_units.admit(vault, caller, {bridges.BRIDGE_PATH, open_page}, lambda _page: True)
    assert [(item.path, item.text) for item in items] == [(open_page, "Evening shifts end at ten")]


def test_a_rule_a_finding_replaced_on_its_page_is_not_served_as_in_force(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A successor of another kind must still retire the rule it replaced, or the agent applies a dead rule."""
    finding = "The kiln now fires glaze loads on Saturdays as well."
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [constraint] {EARLIER} (2026-03-01) ^weekdays\n\n"
        f"## Finding\n- id: saturdays\n- relations: supersedes: [[#weekdays]]\n\n{finding}\n"
    ))
    _ready(vault)

    block = _recall_over_mcp(maps)["standing_rules"]

    assert EARLIER not in [item["text"] for item in block.get("items", ())]
    assert block["state"] == "empty"


def test_a_rule_names_the_unit_of_another_kind_it_replaced(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """Without it the agent shows a changed rule as if it had always held. In a chain the rule names the unit it
    replaced, not the first rule of the chain."""
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        "- [constraint] The kiln rests on Mondays ^mondays\n\n"
        f"## Requirement\n- id: weekdays\n- relations: supersedes: [[#mondays]]\n\n{EARLIER}\n\n"
        f"## Decision\n- id: weekends\n- relations: supersedes: [[#weekdays]]\n\n{LATER}\n"
    ))
    _ready(vault)

    block = _recall_over_mcp(maps)["standing_rules"]

    assert [item["text"] for item in block["items"]] == [LATER]
    assert block["items"][0]["replaced"]["text"] == EARLIER


def test_a_rule_that_replaced_several_units_names_the_earlier_rule_and_counts_the_rest(
    vault: Path, maps: pytest.MonkeyPatch,
) -> None:
    """Showing only the finding would hide that a rule changed; showing one with no count would hide the other."""
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [finding] The sitter is away at weekends ^sitter\n\n- [constraint] {EARLIER} ^weekdays\n\n"
        "## Decision\n- id: weekends\n- relations: supersedes: [[#sitter]], supersedes: [[#weekdays]]\n\n"
        f"{LATER}\n"
    ))
    _ready(vault)

    [item] = _recall_over_mcp(maps)["standing_rules"]["items"]

    assert (item["replaced"]["text"], item["replaced"]["more"]) == (EARLIER, 1)
    assert hook._rule_line(item) == standing_rules.item_line(item)


def test_a_stored_replacement_spelled_in_the_stored_scheme_retires_its_rule(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """In store mode a replacement lives only as a stored edge whose refs use the stored scheme; matched raw, it never
    retired the old rule, so both rules read as in force."""
    from evermatter import (
        context_refs,
        context_views,
        lifecycle_statuses,
        relation_registry,
        unit_edges,
    )
    from evermatter.vault_store import mode

    page = _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [constraint] {EARLIER} ^weekdays\n\n- [constraint] {LATER} ^weekends\n"
    ))
    _ready(vault)
    with principal.request_scope(OWNER):
        caller = context_views.CallerView.current(vault, principal=OWNER)
        admitted = session_units.admit(vault, caller, {page}, lambda _page: True, with_pairs=True)
    earlier, later = sorted(admitted.items, key=lambda item: item.ref.endswith("#weekends"))
    path = later.path
    maps.setattr(unit_edges, "current_supersessions", lambda *_args: {
        path: [(context_refs.stored(later.ref), context_refs.stored(earlier.ref))],
    })
    maps.setattr(mode, "store_mode_for_reads", lambda _root: True)
    # The fixture has no store to load a vault registry from; the core registry names `supersedes`.
    maps.setattr(relation_registry, "load_registry", lambda *_args, **_kwargs: relation_registry.core_registry())

    annotated, pairs = working_set_currency.annotate(
        admitted.items, status_basis=lifecycle_statuses.Basis(vault), pairs=True,
    )

    assert {item.ref: item.lifecycle for item in annotated}[earlier.ref] == working_set_currency.SUPERSEDED
    assert pairs == ((path, later.ref, earlier.ref),)


def test_an_answering_relation_is_not_a_replacement(vault: Path, maps: pytest.MonkeyPatch) -> None:
    answer = "Glaze loads fire at cone 6 from now on."
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n## Question\n- id: which-cone\n\nWhich cone suits glaze loads?\n\n"
        f"## Decision\n- id: cone-six\n- relations: answers: [[#which-cone]]\n\n{answer}\n"
    ))
    _ready(vault)

    block = _activate(vault, turn=TURN, max_chars=8000)["standing_rules"]

    [item] = block["items"]
    assert (item["text"], item["replaced"]) == (answer, None)


def test_a_category_the_vault_marks_standing_through_the_governed_save_is_served(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A vault records its rules under its own category; the block must read the trait, not the shipped names."""
    from evermatter import commands, semantic_language_registry

    rule = "Nobody fires the kiln alone after dark"
    noted = "The kiln's lid hinge squeaks when it is hot"
    _schedule(vault, f"Glaze firing schedule for the kiln.\n\n- [house_rule] {rule} ^alone\n\n- [observation] {noted} ^hinge\n")
    with principal.library_scope():
        current = commands.op_schema_memory(vault, subject="categories", operation="inspect")
        saved = commands.op_schema_memory(
            vault, subject="categories", operation="save",
            proposal={"upsert": {"house_rule": {"description": "A rule the studio keeps.", "attributes": {"traits": ["standing"]}}}},
            expected_hash=current["content_hash"], why="the studio's rules are recorded as house rules",
        )
    _ready(vault)

    block = _activate(vault, turn=TURN, max_chars=8000)["standing_rules"]

    assert saved.get("findings", []) == []
    assert "house_rule" in semantic_language_registry.load_registry(vault).categories_with("standing")
    # The undeclared category on the same page stays out.
    assert [item["text"] for item in block["items"]] == [rule]


# --------------------------------------------------------------------------- #
# Placement, record and hook
# --------------------------------------------------------------------------- #


def test_the_block_follows_positions_and_its_refs_are_recorded_without_text(vault: Path, maps: pytest.MonkeyPatch) -> None:
    _schedule(vault, SCHEDULE + "\n- [preference] I prefer a slow cool for celadon glaze (2026-03-02) ^slow-cool\n")
    _ready(vault)

    packet = _activate(vault, turn=TURN, max_chars=8000)
    with principal.request_scope(OWNER):
        record = served_context.read(vault, served_context_id=packet["served_context_id"])["record"]

    assert list(packet)[:2] == ["positions", "standing_rules"]
    first = packet["standing_rules"]["items"][0]
    assert record["standing_rules"] == {
        "state": "ready", "supersession": "checked",
        "refs": [item["ref"] for item in packet["standing_rules"]["items"]],
        "replaced_refs": [first["replaced"]["ref"]], "overflow_refs": [],
    }
    assert LATER not in json.dumps(record)


def test_the_hook_renders_the_rules_after_positions_and_says_when_they_are_not_the_whole() -> None:
    item = {
        "text": LATER, "ref": "exomem://vault/log.md#weekends", "title": "Kiln log", "page_ref": "log.md",
        "shares_turn_terms": True, "replaced": {"text": EARLIER, "date": "2026-03-01", "ref": "exomem://vault/log.md#weekdays"},
    }
    ready = {
        "about": standing_rules.ABOUT, "state": "ready", "supersession": "unchecked", "items": [item],
        "overflow_refs": ["exomem://vault/log.md#more"], "omitted": 2,
    }
    turned_off = {
        "about": standing_rules.ABOUT, "state": "unavailable", "supersession": "unchecked", "reason": "slice_off",
        "items": [], "overflow_refs": [], "omitted": 0,
    }

    assert hook._format_standing_rules_block(ready).splitlines() == [
        f"- rules in force (supersession unchecked): {standing_rules.ABOUT}",
        *standing_rules.item_line(item).splitlines(),
        standing_rules.overflow_line(ready["overflow_refs"], 2),
    ]
    assert hook._format_standing_rules_block(turned_off) == (
        "- rules in force unavailable (slice_off): rules may exist that are not shown; search before you treat one as absent"
    )
    assert hook._format_standing_rules_block({**turned_off, "state": "empty", "reason": None}) == ""
    assert hook._STANDING_RULES_MAX_CHARS == activation_conventions.BUDGET_BOUNDS["standing_rules_max_chars"][1]


def test_admit_returns_its_pairs_only_to_a_caller_that_asks(vault: Path) -> None:
    """Other callers of `admit` keep their two-value answer; the pairs it resolves are opt-in."""
    page = _schedule(vault)
    _ready(vault)
    from evermatter import context_views

    with principal.request_scope(OWNER):
        caller = context_views.CallerView.current(vault, principal=OWNER)
        plain = session_units.admit(vault, caller, {page}, lambda _page: True)
        detailed = session_units.admit(vault, caller, {page}, lambda _page: True, with_pairs=True)

    assert isinstance(plain, tuple) and len(plain) == 2
    assert [(path, successor.rpartition("#")[2], earlier.ref.rpartition("#")[2]) for path, successor, earlier in detailed.pairs] == [
        (page, "weekends", "weekdays"),
    ]


def test_admit_hands_every_block_a_line_as_it_was_written(vault: Path) -> None:
    """The stance, the profiles, the positions and the rules take their text here: the brackets and the tags after a
    sentence are part of it, and a date that the line carries beside its text is not said twice."""
    page = _schedule(
        vault,
        "Glaze firing schedule for the kiln.\n\n"
        "- [constraint] Fire glaze loads on weekdays only (except a commission due on a Monday) ^excepted\n"
        "- [constraint] Candle bisque loads overnight (2026-03-01) ^dated\n"
        "- [decision] Vent the kiln room first #safety (2026-03-02, unless the door stands open) ^both\n",
    )
    _ready(vault)
    from evermatter import context_views

    with principal.request_scope(OWNER):
        caller = context_views.CallerView.current(vault, principal=OWNER)
        items, _basis = session_units.admit(vault, caller, {page}, lambda _page: True)

    assert [(item.text, item.sentence, item.updated) for item in items] == [
        (
            "Fire glaze loads on weekdays only (except a commission due on a Monday)",
            "Fire glaze loads on weekdays only", "",
        ),
        ("Candle bisque loads overnight", "Candle bisque loads overnight", "2026-03-01"),
        (
            "Vent the kiln room first #safety (2026-03-02, unless the door stands open)",
            "Vent the kiln room first", "2026-03-02",
        ),
    ]


def _changed(vault: Path, dates: str) -> None:
    """One rule, and the change to it that states `dates`."""
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [constraint] {EARLIER} ^weekdays\n\n"
        f"## Constraint\n- id: weekends\n{dates}- relations: supersedes: [[#weekdays]]\n\n{LATER}\n"
    ))
    _ready(vault)


def _lines(vault: Path, maps: pytest.MonkeyPatch) -> dict[str, Any]:
    items = _recall_over_mcp(maps)["standing_rules"]["items"]
    return {item["text"]: (item.get("replaced") or {}).get("text") for item in items}


def test_a_change_that_starts_later_leaves_todays_rule_in_force(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A change saved ahead of its day was served as in force, and today's rule as replaced."""
    start = (date.today() + timedelta(days=2)).isoformat()
    _changed(vault, f"- as_of: {start}\n")

    assert _lines(vault, maps) == {EARLIER: None, f"[Not in force before {start}] {LATER}": None}


def test_a_later_line_that_starts_with_a_bracket_is_still_marked(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """A line may open with a link or a label of its own, and it still has to say that it does not hold yet."""
    start = (date.today() + timedelta(days=2)).isoformat()
    later = f"[new] {LATER}"
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [constraint] {EARLIER} ^weekdays\n\n"
        f"## Constraint\n- id: weekends\n- as_of: {start}\n- relations: supersedes: [[#weekdays]]\n\n{later}\n"
    ))
    _ready(vault)

    assert _lines(vault, maps) == {EARLIER: None, f"[Not in force before {start}] {later}": None}


def test_a_change_that_starts_today_replaces_the_rule(vault: Path, maps: pytest.MonkeyPatch) -> None:
    _changed(vault, f"- as_of: {date.today().isoformat()}\n")

    assert _lines(vault, maps) == {LATER: EARLIER}


def test_a_change_that_has_ended_gives_the_earlier_rule_back_without_claiming_it_holds(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """Its end retired the change and the change still retired the rule, so no rule was left."""
    ended = (date.today() - timedelta(days=2)).isoformat()
    _changed(vault, f"- as_of: 2026-01-01\n- until: {ended}\n")

    mark = f"[Not confirmed in force: a change to this ran from 2026-01-01 to {ended}; read that change first]"
    assert _lines(vault, maps) == {f"{mark} {EARLIER}": None}


def test_a_rule_retired_by_a_lasting_change_stays_retired_after_an_exception_to_it_ends(
    vault: Path, maps: pytest.MonkeyPatch,
) -> None:
    """Saved as two lines, a lasting withdrawal and a bounded exception to it, the old rule has no way back."""
    ended = (date.today() - timedelta(days=2)).isoformat()
    lasting = "The kiln has no fixed firing day any more."
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [constraint] {EARLIER} ^weekdays\n\n"
        f"## Constraint\n- id: any-day\n- relations: supersedes: [[#weekdays]]\n\n{lasting}\n\n"
        f"## Constraint\n- id: holiday\n- as_of: 2026-01-01\n- until: {ended}\n- relations: supersedes: [[#any-day]]\n\n"
        f"{LATER}\n"
    ))
    _ready(vault)

    lines = _lines(vault, maps)

    assert [text for text in lines if EARLIER in text] == []
    assert [text for text in lines if text.endswith(lasting)] and list(lines.values()) == [EARLIER]


def test_a_rule_that_ended_itself_does_not_come_back_when_its_temporary_change_ends(
    vault: Path, maps: pytest.MonkeyPatch,
) -> None:
    """The owner withdrew the rule for good while a temporary change stood in for it."""
    withdrawn, ended = ((date.today() - timedelta(days=days)).isoformat() for days in (3, 2))
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [decision] {UNDATED}\n\n"
        f"## Constraint\n- id: weekdays\n- until: {withdrawn}\n\n{EARLIER}\n\n"
        f"## Constraint\n- id: weekends\n- as_of: 2026-01-01\n- until: {ended}\n- relations: supersedes: [[#weekdays]]\n\n"
        f"{LATER}\n"
    ))
    _ready(vault)

    assert [text for text in _lines(vault, maps) if EARLIER in text or "a change to this" in text] == []


@pytest.mark.parametrize(("first", "second", "served"), [
    # A change that ran and was then replaced keeps the first rule replaced, although it has an end date.
    ("- as_of: 2026-01-01\n- until: 2026-02-01\n", "- as_of: 2026-02-02\n", ["third"]),
    # Two planned changes: the first rule holds today, and each change says from when.
    ("- as_of: {2}\n", "- as_of: {9}\n", ["first", "later {2} second", "later {9} third"]),
    # A planned change that is changed again before its day never holds. Nothing changes until the new one starts.
    ("- as_of: {9}\n", "- as_of: {9}\n", ["first", "later {9} third"]),
    ("- as_of: {9}\n", "- as_of: {2}\n", ["first", "later {2} third"]),
    # A planned change that is called off: only the words of what replaced it say whether the first rule holds.
    ("- as_of: {9}\n", "", ["dropped {9} first", "third"]),
    ("- as_of: {9}\n", "- as_of: {-5}\n", ["dropped {9} first", "third"]),
    # The day of the change that was called off comes, and decides nothing.
    ("- as_of: {-1}\n", "- as_of: {-5}\n", ["dropped {-1} first", "third"]),
    # A change that is corrected from the same day takes its place, so the first rule is replaced.
    ("- as_of: {-5}\n", "- as_of: {-5}\n", ["third"]),
])
def test_a_chain_of_changes_serves_what_holds_today(
    vault: Path, maps: pytest.MonkeyPatch, first: str, second: str, served: list[str]
) -> None:
    days = {number: (date.today() + timedelta(days=number)).isoformat() for number in (-5, -1, 2, 9)}
    marks = {
        "later": "[Not in force before {day}]",
        "dropped": "[Not confirmed in force: a change to this from {day} was itself replaced from an earlier day; "
                   "first read what replaced it]",
    }

    def dated(text: str) -> str:
        for number, day in days.items():
            text = text.replace(f"{{{number}}}", day)
        return text

    words = {name: f"The kiln {name} rule for glaze loads" for name in ("first", "second", "third")}
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [constraint] {words['first']} ^first\n\n"
        f"## Constraint\n- id: second\n{dated(first)}- relations: supersedes: [[#first]]\n\n{words['second']}\n\n"
        f"## Constraint\n- id: third\n{dated(second)}- relations: supersedes: [[#second]]\n\n{words['third']}\n"
    ))
    _ready(vault)

    expected = []
    for entry in served:
        *mark, name = dated(entry).split()
        expected.append(f"{marks[mark[0]].format(day=mark[1])} {words[name]}" if mark else words[name])
    assert sorted(_lines(vault, maps)) == sorted(expected)


def test_a_rule_replaced_through_a_change_that_ended_stays_replaced(vault: Path, maps: pytest.MonkeyPatch) -> None:
    """Only the direct replacement of a rule was read, so the claim behind a claim that had ended was not seen."""
    ended = (date.today() - timedelta(days=2)).isoformat()
    _schedule(vault, (
        "Glaze firing schedule for the kiln.\n\n"
        f"- [decision] {UNDATED}\n"
        f"- [constraint] {EARLIER} ^weekdays\n\n"
        f"## Claim\n- id: trial\n- as_of: 2026-01-01\n- until: {ended}\n- relations: supersedes: [[#weekdays]]\n\n"
        "Any day was tried.\n\n"
        f"## Claim\n- id: kept\n- as_of: {ended}\n- relations: supersedes: [[#trial]]\n\nAny day works.\n"
    ))
    _ready(vault)

    assert list(_lines(vault, maps)) == [UNDATED]
