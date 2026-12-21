"""A recall that runs out of time keeps the context it found and says which call finishes it."""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastmcp import Client
from test_activate_context_maps import _activate
from test_activate_context_surface import _surface_server
from test_activate_context_turn_slice import SLED_TURN, _structured
from test_activation_log import _rows
from test_activation_log import activation_log as activation_log  # noqa: F401 (the pytest fixture)
from test_context_catalogue import _built, _page
from test_context_task_context import PROCEDURE_ID, _activate_within, _approve_procedure, _clock_at
from test_context_views import OWNER, _cold
from test_governance_egress import _external
from test_recorded_positions import TURN as POSITIONS_TURN
from test_recorded_positions import _lead_linking_to_a_long_page, _ready, _starve
from test_working_set_carry import CARRY_TURN, _seed_carry_pages, seed_ordinary_notes
from test_working_set_index import _seed_structure, _write

from evermatter import (
    capabilities,
    context_fit,
    context_task,
    context_views,
    lexstore,
    read_next_action,
    recall_summary,
    request_budget,
    skills_context,
    stance,
    unit_corrections,
    working_set,
    working_set_runtime,
)
from evermatter.governance import principal

ALIGNMENT_TURN = "Inspect the optical alignment before the workshop"
POSITION = "- [preference] I prefer a slow cool below 600 degrees for celadon (2026-03-02) ^slow-cool\n"
MCP_OWNER = principal.owner_principal(surface="mcp")


def _alignment_pages(vault: Path, count: int = 3) -> None:
    """`count` pages that each answer the turn, so each is a lead of its own."""
    for number in range(count):
        _page(vault, f"alignment-visit-{number}", body="Inspect the optical alignment before the workshop.\n")
    _built(vault).close()
    lexstore.ensure_fresh(vault)


def _deadline_after_guard_checks(monkeypatch: pytest.MonkeyPatch, checks: int) -> list[str]:
    """The call's deadline arrives once the final guard has rechecked `checks` sources; returns the sources it rechecked.

    Only the guard passes the raw hash it recorded, so compile's own reads, which come first, are untouched.
    """
    clock = _clock_at(monkeypatch)
    read = context_task.vault.read_bounded_guarded_bytes
    rechecked: list[str] = []

    def read_then_run_out_of_time(root, source_ref, **kwargs):
        if kwargs.get("expected_hash") is not None and len(rechecked) == checks:
            clock[0] += 60.0
        found = read(root, source_ref, **kwargs)
        if kwargs.get("expected_hash") is not None and len(rechecked) < checks:
            rechecked.append(source_ref)
        return found

    monkeypatch.setattr(context_task.vault, "read_bounded_guarded_bytes", read_then_run_out_of_time)
    return rechecked


@pytest.mark.parametrize("caller", [OWNER, _external()], ids=["owner", "restricted"])
def test_a_deadline_during_the_guard_serves_the_leads_it_rechecked_and_resets_nothing(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caller
) -> None:
    """The guard withheld every lead when the deadline reached it between two rechecks, and reset the held methods."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    _alignment_pages(vault)
    found = _activate_within(vault, 50, caller=caller, turn=ALIGNMENT_TURN, max_chars=8000)[0]["task_context"]["candidates"]
    assert len(found) > 1

    rechecked = _deadline_after_guard_checks(monkeypatch, checks=1)
    packet, budget = _activate_within(vault, 50, caller=caller, turn=ALIGNMENT_TURN, max_chars=8000)
    task = packet["task_context"]

    assert [item["source_ref"] for item in task["candidates"]] == rechecked == [found[0]["source_ref"]]
    assert task["state"] == "partial" and task["methods"]["reset"] is False
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert context_task.GUARD_STAGE in budget.truncated


def test_a_changed_source_still_withholds_the_whole_block_and_resets(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Keeping a checked prefix on a deadline must not keep one on a mismatch: a lead that changed after compile
    means the block is stale as a whole, as it was before. The block says why, and the log names the failed recheck."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _alignment_pages(vault)
    guard = context_task.guarded

    def last_lead_changes_first(root, caller, block, **kwargs):
        last = block["candidates"][-1]["source_ref"]
        (root / last).write_text((root / last).read_text() + "\nA late edit.\n")
        return guard(root, caller, block, **kwargs)

    monkeypatch.setattr(context_task, "guarded", last_lead_changes_first)
    with caplog.at_level("WARNING", logger="evermatter.context_task"):
        task = _activate(vault, turn=ALIGNMENT_TURN, max_chars=8000)["task_context"]

    assert task["candidates"] == [] and task["methods"]["items"] == []
    assert task["methods"]["reset"] is True
    assert task["state"] == "partial" and {"role": "task_context", "reason": "lane_failed"} in task["missing"]
    assert "withheld at the final guard: item" in caplog.text and "PATH_GUARD" in caplog.text


def _held_method(vault: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, dict]:
    """An approved method page and the first call's reply, whose continuity holds the method."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    method = _page(
        vault, "reference-comparison", f"exomem_id: {PROCEDURE_ID}\n",
        body="- [technique] Inspect optical alignment against the reference target ^alignment\n\nExclude handheld field checks.\n",
    )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _approve_procedure(vault, method)
    first = _activate(vault, turn=ALIGNMENT_TURN, max_chars=8000)
    assert [item["source_ref"] for item in first["task_context"]["methods"]["items"]] == [method]
    return method, first


def _held_after(packet: dict) -> list[str]:
    return [item["source_ref"] for item in working_set_runtime.decode_continuity(packet["continuity"])["method_versions"]]


def test_a_deadline_while_held_methods_are_rechecked_keeps_them_for_the_next_call(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deadline during the recheck read as a mismatch, so the next call forgot a method that nobody had changed."""
    method, first = _held_method(vault, monkeypatch)
    with monkeypatch.context() as starved:
        clock = _clock_at(starved)
        revalidate = context_task._revalidate

        def starved_before_the_recheck(*args, **kwargs):
            clock[0] += 60.0
            return revalidate(*args, **kwargs)

        starved.setattr(context_task, "_revalidate", starved_before_the_recheck)
        cut, _budget = _activate_within(vault, 50, turn=ALIGNMENT_TURN, continuity=first["continuity"], max_chars=8000)

    assert cut["task_context"]["methods"]["reset"] is False and cut["task_context"]["state"] == "partial"
    assert _held_after(cut) == [method]
    # The method is still held, so the next call rechecks it: a change made meanwhile resets it.
    page = vault / method
    page.write_text(page.read_text().replace("Exclude handheld field checks.", "Exclude all optical alignment checks."))
    later = _activate(vault, turn=ALIGNMENT_TURN, continuity=cut["continuity"], max_chars=8000)
    assert later["task_context"]["methods"]["reset"] is True


def test_a_deadline_after_the_leads_are_projected_keeps_them_and_resets_nothing(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deadline in a stage after projection (method fit, declared methods, context fit, approvals) emptied the
    block, though every projected lead was complete and the guard had its time kept for them."""
    _alignment_pages(vault)
    method, first = _held_method(vault, monkeypatch)
    found = _activate(vault, turn=ALIGNMENT_TURN, continuity=first["continuity"], max_chars=8000)["task_context"]
    assert found["candidates"]

    def stops_at_the_budget(*args, **kwargs):
        raise working_set.BudgetExhausted("working_set.task_context")

    # Only the injected deadline should affect the reply, even on a busy runner.
    _clock_at(monkeypatch)
    monkeypatch.setattr(context_fit, "interpret", stops_at_the_budget)
    packet, _budget = _activate_within(vault, 50, turn=ALIGNMENT_TURN, continuity=first["continuity"], max_chars=8000)

    task = packet["task_context"]
    served = {item["source_ref"] for item in task["candidates"]}
    assert {item["source_ref"] for item in found["candidates"]} <= served
    # No approval was read, so no method is served; the held one stays held for the next call to recheck.
    assert task["methods"]["items"] == [] and task["methods"]["reset"] is False
    assert task["state"] == "partial" and {"role": "task_context", "reason": "budget"} in task["missing"]
    assert _held_after(packet) == [method]
    assert packet["next_action"]["state"] == "task_refresh"
    assert recall_summary._LIMIT_OUT_OF_TIME in packet["limits"]
    assert recall_summary._LIMIT_DID_NOT_FIT not in packet["limits"]


def test_a_budget_stop_that_escapes_discovery_cuts_the_block_without_a_reset(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catch-all treated a budget stop as a lane failure: an `unavailable` block, a reset, and positions that
    reported a failed lane where time had run out."""
    method, first = _held_method(vault, monkeypatch)

    def stops_at_the_budget(*args, **kwargs):
        raise working_set.BudgetExhausted("working_set.task_context")

    monkeypatch.setattr(working_set, "task_candidates", stops_at_the_budget)
    packet = _activate(vault, turn=ALIGNMENT_TURN, continuity=first["continuity"], max_chars=8000)

    task = packet["task_context"]
    assert task["state"] == "partial" and task["candidates"] == [] and task["methods"]["reset"] is False
    assert {"role": "task_context", "reason": "budget"} in task["missing"]
    assert _held_after(packet) == [method]
    assert packet["positions"]["state"] == "unavailable" and packet["positions"]["reason"] == "budget"


def test_positions_are_served_when_a_later_block_spends_the_budget(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Positions compiled after the recurrence pointers and the profiles, so a slow one of those cost the answer."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _lead_linking_to_a_long_page(vault, POSITION)
    _ready(vault)
    # The replaced-unit lookup has its own 0.1 s deadline, which a loaded host misses and reports as `currency`;
    # this case is about the request budget, not that lookup.
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    budget = request_budget.RequestBudget(seconds=50)
    recurrence = context_views._recurrence_block

    def spends_the_budget(*args, **kwargs):
        budget.deadline = time.monotonic() - 1
        current = request_budget.current()
        if current is not None:
            current.deadline = budget.deadline
        return recurrence(*args, **kwargs)

    monkeypatch.setattr(context_views, "_recurrence_block", spends_the_budget)
    token = request_budget.set_current(budget)
    try:
        packet = _activate(vault, turn=POSITIONS_TURN, max_chars=8000)
    finally:
        request_budget.reset_current(token)

    assert packet["positions"]["state"] == "ready", (packet["positions"], budget.skipped, budget.truncated)
    assert [unit["ref"] for unit in packet["positions"]["items"]]
    assert "working_set.recurrence" in budget.truncated


def _tool(command: str) -> str:
    return capabilities.active_spell_call(command, {})[0]


def _cut_reply(vault: Path, monkeypatch: pytest.MonkeyPatch, stage: str, *, caller=MCP_OWNER, **call) -> dict:
    """The reply to a call whose request budget cuts `stage` and no other."""
    _starve(monkeypatch, stage)
    return _activate_within(vault, 50, caller=caller, max_chars=8000, **call)[0]


def test_a_reply_the_budget_cut_names_the_blocks_the_subject_and_the_call_that_finishes_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cut reply used to point the agent at `skill_check`, so it read the leads it had and never asked again for
    the context that was cut."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _structured(vault)
    reply = _cut_reply(vault, monkeypatch, "working_set.task_context", turn=SLED_TURN)["next_action"]

    assert reply["state"] == "task_refresh" and reply["tool"] == _tool("activate_context")
    assert reply["args"] == {"turn": SLED_TURN, "trigger": "task_refresh", "conversation": {"focus": "Cargo Sled"}}
    assert len(reply["say"]) <= read_next_action.MAX_CHARS
    assert "task context" in reply["say"] and '"Cargo Sled"' in reply["say"] and "continuity" in reply["say"]


LONG_TITLES = (
    "Annelise Marguerite Vandenbroucke Oyelaran-Castellanos",
    "Bartholomew Ignatius Fairweather-Montgomery Okonkwo",
    "Constance Evangeline Whitcombe-Harrington Lindqvist",
)


def test_long_subject_titles_reach_the_refresh_call_whole(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The follow-up used to drop subjects whose quoted titles did not fit `say`, so the refresh lost its focus. It
    then pointed a turn too long for `args` at `args` the reply left out."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed_structure(vault)
    for title in LONG_TITLES:
        _write(
            vault / "Knowledge Base" / "Entities" / "People" / f"{title}.md",
            f"---\ntype: entity\nentity_type: person\nstatus: active\n---\n\n# {title}\n\n## Summary\n\nA rope-access instructor.\n",
        )
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    turn = f"What do {LONG_TITLES[0]}, {LONG_TITLES[1]} and {LONG_TITLES[2]} teach?"
    _starve(monkeypatch, "working_set.task_context")
    reply = _activate_within(vault, 50, caller=MCP_OWNER, max_chars=8000, turn=turn)[0]["next_action"]

    assert reply["state"] == "task_refresh"
    assert sorted(reply["args"]["conversation"]["focus"].split(", ")) == sorted(LONG_TITLES)
    assert len(reply["say"]) <= read_next_action.MAX_CHARS

    # A turn too long to repeat in `args` leaves them out, so the text must not send the agent to them.
    long_turn = turn + " Some background on the course." * 40
    reply = _activate_within(vault, 50, caller=MCP_OWNER, max_chars=8000, turn=long_turn)[0]["next_action"]
    assert reply["state"] == "task_refresh" and "args" not in reply and "args" not in reply["say"]


@pytest.mark.parametrize(
    ("stage", "block"),
    [("working_set.task_context", "task context"), ("working_set.positions", "positions"), ("working_set.profiles", "topic profiles")],
)
def test_the_follow_up_names_only_the_block_the_budget_cut(
    vault: Path, monkeypatch: pytest.MonkeyPatch, stage: str, block: str
) -> None:
    """With no subject resolved, the follow-up still names what was cut and repeats the turn, with no focus to invent."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _lead_linking_to_a_long_page(vault, POSITION)
    _ready(vault)
    reply = _cut_reply(vault, monkeypatch, stage, turn=POSITIONS_TURN)["next_action"]

    assert reply["state"] == "task_refresh"
    assert [name for name in ("task context", "positions", "topic profiles") if name in reply["say"]] == [block]
    assert reply["args"] == {"turn": POSITIONS_TURN, "trigger": "task_refresh"}


def test_a_character_cut_gives_no_refresh(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A refresh at the same size would be cut at the same place, so a size cut must not send the agent round again."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _alignment_pages(vault)
    packet = _activate(vault, caller=MCP_OWNER, turn=ALIGNMENT_TURN, max_chars=1000)

    assert {"role": "task_context", "reason": "budget"} in packet["task_context"]["missing"]
    assert "request_budget" not in packet
    assert (packet.get("next_action") or {}).get("state") != "task_refresh"


def test_a_refresh_the_budget_cut_again_points_at_search_and_not_at_another_refresh(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An agent that is told to refresh each time a refresh is cut loops until its own turn limit."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _structured(vault)
    first = _cut_reply(vault, monkeypatch, "working_set.task_context", turn=SLED_TURN)["next_action"]
    # The agent makes exactly the call it was given, and the budget cuts that one too.
    again = _cut_reply(vault, monkeypatch, "working_set.task_context", **first["args"])["next_action"]

    assert again["state"] == "refresh_cut" and again["tool"] == _tool("search_memory")
    assert again["args"] == {"query": "Cargo Sled"}
    assert "recall again" in again["say"]


def test_a_cut_recall_without_a_lead_does_not_tell_the_agent_that_nothing_matches(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Agents repeat the first sentence, so a search that the deadline cut reached the person as "memory has nothing"."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _lead_linking_to_a_long_page(vault, POSITION)
    _ready(vault)
    mcp = _surface_server(monkeypatch)

    def recall() -> dict:
        async def call() -> dict:
            async with Client(mcp) as client:
                # Only a page's body answers this, so no name match gives the cut recall a lead.
                return (await client.call_tool("recall_context", {"turn": "How slowly should celadon cool?"})).structured_content

        return asyncio.run(call())

    assert recall()["user_summary"].startswith("Memory found")
    _starve(monkeypatch, "working_set.task_context")
    reply = recall()

    assert recall_summary._LIMIT_OUT_OF_TIME in reply["limits"]
    assert reply["user_summary"].startswith("Memory did not finish searching, so it cannot say whether it holds this")
    assert "Nothing" not in reply["user_summary"] and "search_memory" in reply["user_summary"]
    assert reply["next_action"]["tool"] == "search_memory" and "recall_context" not in reply["next_action"]["say"]


def test_a_method_reset_outranks_the_refresh(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A reset says the held methods are gone, which the agent must act on before it asks again for what was cut."""
    method, first = _held_method(vault, monkeypatch)
    page = vault / method
    page.write_text(page.read_text().replace("Exclude handheld field checks.", "Exclude all optical alignment checks."))
    packet = _cut_reply(
        vault, monkeypatch, "working_set.profiles", turn=ALIGNMENT_TURN, continuity=first["continuity"],
    )

    assert packet["task_context"]["methods"]["reset"] is True
    assert packet["next_action"]["state"] == "method_reset"


def test_a_hook_door_call_gets_the_text_without_subjects_or_a_continuity_instruction(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The hook holds its own continuity and writes its own call, so telling it to pass the reply's continuity or
    to focus on a title would have it do both twice."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _structured(vault)
    reply = _cut_reply(vault, monkeypatch, "working_set.task_context", caller=OWNER, turn=SLED_TURN)["next_action"]

    assert reply["state"] == "task_refresh" and "args" not in reply
    shown = read_next_action.templates(*(capabilities.active_call_text(name, {}) for name in ("activate_context", "read_memory", "search_memory")))
    assert reply["say"] == shown["task_refresh"]
    assert "Cargo Sled" not in reply["say"] and "continuity" not in reply["say"]


def test_a_turn_too_long_to_repeat_is_left_out_of_the_arguments(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The refresh arguments repeat the turn, so a long one would double the reply; the agent holds its own copy."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _structured(vault)
    long_turn = f"{SLED_TURN} " + "Please keep every constraint in view. " * 40
    reply = _cut_reply(vault, monkeypatch, "working_set.task_context", turn=long_turn)["next_action"]

    assert reply["state"] == "task_refresh" and "args" not in reply and "task context" in reply["say"]


def test_the_activation_row_records_the_trigger_and_what_the_guard_kept(
    vault: Path, monkeypatch: pytest.MonkeyPatch, activation_log: Path
) -> None:
    """The live comparison of cut recalls reads these two fields; a guard that did not run must not read as 0 kept."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _alignment_pages(vault)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "anchors")
    _activate(vault, turn=ALIGNMENT_TURN)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    found = _activate_within(vault, 50, turn=ALIGNMENT_TURN, max_chars=8000)[0]["task_context"]["candidates"]
    _deadline_after_guard_checks(monkeypatch, checks=1)
    _activate_within(vault, 50, turn=ALIGNMENT_TURN, trigger="task_refresh", max_chars=8000)

    no_guard, whole, cut = _rows(activation_log)
    assert no_guard["task_context_guard"] is None
    assert whole["task_context_guard"]["stop"] is None
    assert cut["trigger"] == "task_refresh"
    assert cut["task_context_guard"]["kept"] == 1 and cut["task_context_guard"]["found"] == len(found)
    assert cut["task_context_guard"]["stop"] == "deadline"
    assert isinstance(cut["task_context_guard"]["ms"], int) and cut["task_context_guard"]["ms"] >= 0


def test_the_carry_reports_its_admission_readiness_and_query_as_spans(
    vault: Path, monkeypatch: pytest.MonkeyPatch, activation_log: Path
) -> None:
    """A slow carry was one span, so a lock wait could not be told from a query that ran long."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _seed_carry_pages(vault)
    seed_ordinary_notes(vault)
    _seed_structure(vault)
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    _cold()
    _activate(vault, turn=CARRY_TURN, max_chars=8000)

    names = {span["name"] for span in _rows(activation_log)[-1]["spans"]}
    assert {"working_set.carry", "working_set.carry_admission", "working_set.carry_readiness", "working_set.carry_query"} <= names


@pytest.mark.parametrize(
    ("stage", "owner", "compiler"),
    [
        ("working_set.stance", stance, "compile_block"),
        ("working_set.recurrence", context_views, "_recurrence_block"),
        ("working_set.skills", skills_context, "compile_listing"),
    ],
)
def test_an_optional_block_is_not_started_when_half_a_second_is_left(
    vault: Path, monkeypatch: pytest.MonkeyPatch, stage: str, owner, compiler: str
) -> None:
    """These three blocks must not start on any time left: the stage reserve is one second, so half a second
    leaves the compile unstarted and the response names the stage."""
    _seed_structure(vault)
    _built(vault).close()
    started: list[str] = []
    monkeypatch.setattr(owner, compiler, lambda *args, **kwargs: started.append(stage))

    def activation_packet(budget: request_budget.RequestBudget | None) -> None:
        token = request_budget.set_current(budget)
        try:
            with principal.request_scope(OWNER), principal.invocation_scope():
                context_views.activation_packet(vault, 4000, generation={})
        finally:
            request_budget.reset_current(token)

    activation_packet(None)
    assert started == [stage], "without a budget the block compiles, so the next case proves the gate"

    started.clear()
    clock = _clock_at(monkeypatch)
    budget = request_budget.RequestBudget(seconds=50)
    usable = context_views._usable

    def half_a_second_left(prepared):
        clock[0] = budget.deadline - 0.5
        return usable(prepared)

    monkeypatch.setattr(context_views, "_usable", half_a_second_left)
    activation_packet(budget)

    assert started == []
    assert stage in budget.skipped


def test_the_light_guard_recheck_does_not_resolve_methods_for_candidate_only_leads(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lead with no method item needs only its exact bytes rechecked, not another method projection."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _alignment_pages(vault)
    current_methods = context_task._current_methods
    guard = context_task.guarded
    armed = [False]

    def methods_while_guarded(*args, **kwargs):
        if armed[0]:
            raise AssertionError("the light recheck resolved methods")
        return current_methods(*args, **kwargs)

    def guard_with_methods_armed(*args, **kwargs):
        armed[0] = True
        try:
            return guard(*args, **kwargs)
        finally:
            armed[0] = False

    monkeypatch.setattr(context_task, "_current_methods", methods_while_guarded)
    monkeypatch.setattr(context_task, "guarded", guard_with_methods_armed)
    packet = _activate(vault, turn=ALIGNMENT_TURN, max_chars=8000)

    assert len(packet["task_context"]["candidates"]) >= 3


def test_a_page_invisible_before_the_light_recheck_withholds_as_absent(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, activation_log: Path
) -> None:
    """The cheap recheck keeps the admission decision of the full one: a page no longer visible is absent."""
    from evermatter.governance import egress

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _alignment_pages(vault, count=1)
    page_visibility = egress.page_visibility
    guard = context_task.guarded
    hidden = [False]

    def hidden_once_guarded(*args, **kwargs):
        if hidden[0]:
            return egress.PageVisibility.HIDDEN
        return page_visibility(*args, **kwargs)

    def guard_after_access_changes(*args, **kwargs):
        hidden[0] = True
        try:
            return guard(*args, **kwargs)
        finally:
            hidden[0] = False

    monkeypatch.setattr(egress, "page_visibility", hidden_once_guarded)
    monkeypatch.setattr(context_task, "guarded", guard_after_access_changes)
    with caplog.at_level("WARNING", logger="evermatter.context_task"):
        task = _activate(vault, turn=ALIGNMENT_TURN, max_chars=8000)["task_context"]

    assert task["candidates"] == [] and task["methods"]["reset"] is True
    assert "withheld at the final guard" in caplog.text and "absent:visible" in caplog.text
    assert _rows(activation_log)[-1]["task_context_guard"]["stop"] == "absent:visible"


def test_a_caller_invisible_page_withholds_as_absent_caller(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, activation_log: Path
) -> None:
    """The absent diagnostic names the caller filter when that is the leg that refuses the recheck."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _alignment_pages(vault, count=1)
    guard = context_task.guarded

    def guard_with_the_caller_closed(root, caller, block, **kwargs):
        return guard(root, replace(caller, visible=lambda _path: False), block, **kwargs)

    monkeypatch.setattr(context_task, "guarded", guard_with_the_caller_closed)
    with caplog.at_level("WARNING", logger="evermatter.context_task"):
        task = _activate(vault, turn=ALIGNMENT_TURN, max_chars=8000)["task_context"]

    assert task["candidates"] == []
    assert "absent:caller" in caplog.text
    assert _rows(activation_log)[-1]["task_context_guard"]["stop"] == "absent:caller"


def test_a_missing_corpus_page_withholds_as_absent_corpus(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, activation_log: Path
) -> None:
    """The absent diagnostic names the frontmatter corpus when admission passes but the page cannot be restored."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _alignment_pages(vault, count=1)
    cache_get = context_task.find_corpus.CACHE.get
    guard = context_task.guarded
    armed = [False]

    def missing_while_guarded(*args, **kwargs):
        if armed[0]:
            return None
        return cache_get(*args, **kwargs)

    def guard_with_the_corpus_empty(*args, **kwargs):
        armed[0] = True
        try:
            return guard(*args, **kwargs)
        finally:
            armed[0] = False

    monkeypatch.setattr(context_task.find_corpus.CACHE, "get", missing_while_guarded)
    monkeypatch.setattr(context_task, "guarded", guard_with_the_corpus_empty)
    with caplog.at_level("WARNING", logger="evermatter.context_task"):
        task = _activate(vault, turn=ALIGNMENT_TURN, max_chars=8000)["task_context"]

    assert task["candidates"] == []
    assert "absent:corpus" in caplog.text
    assert _rows(activation_log)[-1]["task_context_guard"]["stop"] == "absent:corpus"


def test_a_recheck_that_passes_when_reasked_withholds_as_absent_flapped(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, activation_log: Path
) -> None:
    """A one-call admission flap is named rather than misattributed to a leg that passes when diagnosed."""
    from evermatter.governance import egress

    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _alignment_pages(vault, count=1)
    page_visibility = egress.page_visibility
    guard = context_task.guarded
    armed = [False]
    spent = [False]

    def hidden_once_while_guarded(*args, **kwargs):
        if armed[0] and not spent[0]:
            spent[0] = True
            return egress.PageVisibility.HIDDEN
        return page_visibility(*args, **kwargs)

    def guard_with_one_hidden_answer(*args, **kwargs):
        armed[0] = True
        try:
            return guard(*args, **kwargs)
        finally:
            armed[0] = False

    monkeypatch.setattr(egress, "page_visibility", hidden_once_while_guarded)
    monkeypatch.setattr(context_task, "guarded", guard_with_one_hidden_answer)
    with caplog.at_level("WARNING", logger="evermatter.context_task"):
        task = _activate(vault, turn=ALIGNMENT_TURN, max_chars=8000)["task_context"]

    assert task["candidates"] == []
    assert "absent:flapped" in caplog.text
    assert _rows(activation_log)[-1]["task_context_guard"]["stop"] == "absent:flapped"


def test_a_method_item_still_goes_through_the_full_guard_recheck(
    vault: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A method's unit identity is still enforced; the cheap byte check is only for candidate-only sources."""
    _held_method(vault, monkeypatch)
    holds_method = context_task._holds_method
    guard = context_task.guarded
    armed = [False]

    def method_missing_once_guarded(*args, **kwargs):
        if armed[0]:
            return False
        return holds_method(*args, **kwargs)

    def guard_with_the_method_gone(*args, **kwargs):
        armed[0] = True
        try:
            return guard(*args, **kwargs)
        finally:
            armed[0] = False

    monkeypatch.setattr(context_task, "_holds_method", method_missing_once_guarded)
    monkeypatch.setattr(context_task, "guarded", guard_with_the_method_gone)
    with caplog.at_level("WARNING", logger="evermatter.context_task"):
        task = _activate(vault, turn=ALIGNMENT_TURN, max_chars=8000)["task_context"]

    assert task["methods"]["items"] == [] and task["methods"]["reset"] is True
    assert "withheld at the final guard" in caplog.text and "changed" in caplog.text


def test_the_turn_reading_blocks_leave_the_guard_time_to_keep_the_leads(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A slow optional block may not spend the time the final guard needs for the leads already found."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _alignment_pages(vault)
    found = {item["source_ref"] for item in _activate_within(vault, 50, turn=ALIGNMENT_TURN, max_chars=8000)[0]["task_context"]["candidates"]}
    assert len(found) >= 3
    clock = _clock_at(monkeypatch)
    recurrence = context_views._recurrence_block

    def spends_past_the_call(*args, **kwargs):
        clock[0] += 3.0
        return recurrence(*args, **kwargs)

    monkeypatch.setattr(context_views, "_recurrence_block", spends_past_the_call)
    packet, budget = _activate_within(vault, 1.5, turn=ALIGNMENT_TURN, max_chars=8000)

    assert {item["source_ref"] for item in packet["task_context"]["candidates"]} == found
    assert "working_set.recurrence" in budget.skipped
