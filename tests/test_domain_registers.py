"""Domain registers: the vocabulary tied to the domains whose profiles a maps response serves.

The workflow under test is an agent on a dentistry turn receiving the keys a vault tied to `health`, the parent of
`dentistry`, beside the dentistry profile. Each check names what only a real vault and the real hook catch: a
register that misses its parent's ties, a tie that stays stale behind a cache, a held register sent again, a
register that spends the turn's allowance, and a hook that cuts a register under its render ceiling.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from conftest import initialize_vault_state_offline
from test_context_catalogue import KB, _write
from test_domain_profiles import _activate, _profile, _refresh, _set_budgets

from evermatter import commands, domain_registers, working_set_runtime
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import principal

DENTAL_TURN = "When should I book the next dental cleaning"
# Three relations and one entity type tied to `health`, the parent of `dentistry`.
HEALTH_TIES = {
    "prescribes-health": ("relations", "x.prescribes"),
    "causes-health": ("relations", "causes"),
    "mitigates-health": ("relations", "mitigates"),
    "organization-health": ("entity-types", "organization"),
}
HEALTH_KEYS = [
    {"registry": "entity-types", "key": "organization"},
    {"registry": "relations", "key": "causes"},
    {"registry": "relations", "key": "mitigates"},
    {"registry": "relations", "key": "x.prescribes"},
]


def _save_ties(vault: Path, ties: dict[str, tuple[str, str]]) -> None:
    """Tie each `(registry, key)` to `health` in one save, as an agent does through `schema_memory`."""
    proposal = {
        name: {"description": f"{key} belongs to health", "attributes": {"registry": tied, "key": key, "topics": ["health"]}}
        for name, (tied, key) in ties.items()
    }
    current = commands.op_schema_memory(vault, subject="vocabulary-topics", operation="inspect")
    saved = commands.op_schema_memory(
        vault, subject="vocabulary-topics", operation="save", proposal={"upsert": proposal},
        expected_hash=current["content_hash"], why="the evidence for these entries comes from health pages",
    )
    assert saved["valid"] and saved["saved"] is not None, saved
    _refresh(vault)


def _registers(packet: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["domain"]: entry for entry in packet["domain_registers"]["registers"]}


@pytest.fixture
def registers_vault(tmp_path, monkeypatch):
    """`dentistry` under the shipped `health`, a profile page for each, and the vault relation `x.prescribes`.

    A global profile and two unrelated domain profiles give the keyword reading enough pages to score a match, as the
    domain profiles fixture does.
    """
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _write(tmp_path, f"{KB}/_Schema/source-taxonomy.yaml", "schema_version: 1\ndomains:\n  dentistry: {label: Dentistry, parent: health}\n")
    _write(
        tmp_path, f"{KB}/_Schema/relation-registry.yaml",
        "schema_version: 1\nextensions:\n  x.prescribes: {parent: relates_to, description: Orders a treatment for}\n",
    )
    _write(tmp_path, f"{KB}/_Schema/SKILL.md", "# Memory schema\n")
    schema = Path(commands.__file__).parent / "_scaffold/_Schema/references/page-types.md"
    _write(tmp_path, f"{KB}/_Schema/references/page-types.md", schema.read_text(encoding="utf-8"))
    _profile(tmp_path, "dentistry", ["dentistry"], "- [rule] Book a dental cleaning twice a year and floss nightly. ^teeth\n")
    _profile(tmp_path, "health", ["health"], "- [rule] Walk every morning and sleep eight hours. ^walk\n")
    _profile(tmp_path, "global", None, "- [rule] Keep a source for each claim. ^source\n")
    _profile(tmp_path, "food", ["food"], "- [rule] Slow braises only, never deep frying. ^braise\n")
    _profile(tmp_path, "travel", ["travel"], "- [rule] Night trains over short flights. ^train\n")
    _set_budgets(tmp_path)
    initialize_vault_state_offline(tmp_path, source="domain registers fixture")
    _refresh(tmp_path)
    with principal.library_scope():
        yield tmp_path


def test_a_dentistry_turn_carries_the_keys_tied_to_its_parent_health(registers_vault) -> None:
    """A register that read only the domain's own ties would leave `dentistry` empty."""
    _save_ties(registers_vault, HEALTH_TIES)

    packet = _activate(registers_vault, DENTAL_TURN)

    assert [entry["domain"] for entry in packet["domain_profiles"]["profiles"]] == ["dentistry", "health"]
    dentistry = _registers(packet)["dentistry"]
    assert (dentistry["state"], dentistry["keys"], dentistry["keys_omitted"]) == ("ready", HEALTH_KEYS, 0)


def test_a_new_tie_reaches_the_next_response(registers_vault) -> None:
    """A tie moves no overlay revision: a register cached on that revision would never show the new key."""
    _save_ties(registers_vault, HEALTH_TIES)
    first = _activate(registers_vault, DENTAL_TURN)

    _save_ties(registers_vault, {"supports-health": ("relations", "supports")})
    second = _activate(registers_vault, DENTAL_TURN, continuity=first["continuity"])

    before, after = _registers(first)["dentistry"], _registers(second)["dentistry"]
    assert after["state"] == "ready" and after["generation"] != before["generation"]
    assert {"registry": "relations", "key": "supports"} in after["keys"]


def test_the_hook_receives_an_empty_replacement_after_the_last_tie_is_removed(registers_vault) -> None:
    ties = {"health-domain": ("domains", "health")}
    _save_ties(registers_vault, ties)
    only = [{"registry": "domains", "key": "health"}]
    budget = len(domain_registers.register_line("Dentistry", only, 0)) + 1
    _set_budgets(registers_vault, domain_registers_max_chars=budget)
    first = _activate(registers_vault, DENTAL_TURN)
    assert _registers(first)["dentistry"]["keys"] == only
    current = commands.op_schema_memory(registers_vault, subject="vocabulary-topics", operation="inspect")
    removed = commands.op_schema_memory(
        registers_vault, subject="vocabulary-topics", operation="save", expected_hash=current["content_hash"],
        proposal={"remove": list(ties)}, why="clear this domain's vocabulary register",
    )
    assert removed["valid"], removed
    _refresh(registers_vault)

    second = _activate(registers_vault, DENTAL_TURN, continuity=first["continuity"])

    assert _registers(second)["dentistry"]["cleared"] is True
    rendered = hook._format_domain_registers_block(second["domain_registers"])
    assert "- register Dentistry: empty" in rendered
    third = _activate(registers_vault, DENTAL_TURN, continuity=second["continuity"])
    assert _registers(third)["dentistry"]["state"] == "unchanged"


def test_an_unreadable_register_keeps_previously_held_generation(registers_vault) -> None:
    from evermatter import vocabulary_topics

    _save_ties(registers_vault, HEALTH_TIES)
    first = _activate(registers_vault, DENTAL_TURN)
    vocabulary_topics.registry_path(registers_vault).write_text("entries: [", encoding="utf-8")
    _refresh(registers_vault)

    second = _activate(registers_vault, DENTAL_TURN, continuity=first["continuity"])

    assert second["domain_registers"]["state"] == "unavailable"
    before = _registers(first)["dentistry"]["generation"]
    known = working_set_runtime.held_register_generations(second["domain_registers"], {"dentistry": before})
    assert known == {"dentistry": before}


def test_a_held_register_is_unchanged_and_spends_no_register_budget(registers_vault) -> None:
    """A held register sent again would repeat its keys every turn and crowd out the registers the caller lacks."""
    _save_ties(registers_vault, HEALTH_TIES)
    roomy = _registers(_activate(registers_vault, DENTAL_TURN))["dentistry"]
    _set_budgets(registers_vault, domain_registers_max_chars=len(domain_registers.register_line(roomy["label"], roomy["keys"], 0)) + 1)
    first = _activate(registers_vault, DENTAL_TURN)

    second = _activate(registers_vault, DENTAL_TURN, continuity=first["continuity"])

    assert list(_registers(first)) == ["dentistry"]
    assert [entry["domain"] for entry in first["domain_registers"]["omitted"]] == ["health"]
    held, sent = second["domain_registers"]["registers"]
    assert (held["domain"], held["state"], held["keys"]) == ("dentistry", "unchanged", [])
    assert held["generation"] == _registers(first)["dentistry"]["generation"]
    assert (sent["domain"], sent["state"], sent["keys"]) == ("health", "ready", HEALTH_KEYS)
    assert second["domain_registers"]["omitted"] == []


def test_registers_leave_the_turns_allowance_whole(registers_vault, monkeypatch) -> None:
    """A register charged to `used_chars` or to `max_chars` would cut the map, the slice or the task candidates."""
    _save_ties(registers_vault, HEALTH_TIES)
    # The tie save is owed to the caller as new vocabulary once; this call takes that delivery out of the comparison.
    _activate(registers_vault, DENTAL_TURN, max_chars=700)
    on = _activate(registers_vault, DENTAL_TURN, max_chars=700)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PROFILES", "off")
    working_set_runtime.reset_caches_for_tests()
    off = _activate(registers_vault, DENTAL_TURN, max_chars=700)

    assert _registers(on)["dentistry"]["keys"] == HEALTH_KEYS and "domain_registers" not in off
    assert on["budget"]["used_chars"] == off["budget"]["used_chars"] <= 700
    assert on["map"] == off["map"] and on["turn_slice"] == off["turn_slice"]
    assert on["task_context"]["candidates"] == off["task_context"]["candidates"]


def test_stale_notices_and_ready_keys_share_the_hook_cap(monkeypatch) -> None:
    keys = [{"registry": "relations", "key": "mentions"}]
    ready = domain_registers.register_line("Health", keys, 0)
    cap = len(hook._REGISTERS_HEADER) + len(hook._REGISTERS_STALE_NOTICE) + len(ready) + 1
    monkeypatch.setattr(hook, "_REGISTERS_MAX_CHARS", cap)
    block = {
        "state": "ready",
        "registers": [{"state": "ready", "domain": "health", "label": "Health", "keys": keys}],
        "omitted": [{"domain": "dentistry", "label": "Dentistry", "stale": True}],
    }

    rendered = hook._format_domain_registers_block(block)

    assert len(rendered) <= cap
    assert ready in rendered.splitlines()
    assert "stale" in rendered


def test_the_hook_renders_each_register_whole_beside_a_working_set_that_fills_its_ceiling(registers_vault) -> None:
    """A register charged to the hook's ceiling would push the map or the slice out, and a held register cut is lost."""
    _save_ties(registers_vault, HEALTH_TIES)
    on = _activate(registers_vault, DENTAL_TURN)
    off = {key: value for key, value in on.items() if key != "domain_registers"}
    # A ceiling the working set just fits.
    cap = len(hook._format_map_with_slice(off, 4000, "")[0])

    on_text, on_complete, *_ = hook._format_map_with_slice(on, cap, "")
    off_text, off_complete, *_ = hook._format_map_with_slice(off, cap, "")

    on_lines = on_text.splitlines()
    expected = [
        domain_registers.register_line(entry["label"], entry["keys"], entry["keys_omitted"])
        for entry in on["domain_registers"]["registers"]
    ]
    assert [line for line in on_lines if line.startswith("- register")] == [hook._REGISTERS_HEADER, *expected]
    assert len(expected) == 2 and all("organization" in line and "x.prescribes" in line for line in expected)
    assert [line for line in on_lines if not line.startswith("- register")] == off_text.splitlines()
    assert on_complete == off_complete


def test_an_unreadable_entry_elsewhere_in_a_tied_registry_keeps_the_register(registers_vault) -> None:
    """A register that treated any entry finding as a failed read would turn `unavailable` and drop every tie."""
    _save_ties(registers_vault, HEALTH_TIES)
    _write(
        registers_vault, f"{KB}/_Schema/relation-registry.yaml",
        "schema_version: 1\nextensions:\n  x.prescribes: {parent: relates_to, description: Orders a treatment for}\n"
        "  x.typo: {parent: no_such_parent, description: A relation with a missing parent}\n",
    )
    _refresh(registers_vault)

    dentistry = _registers(_activate(registers_vault, DENTAL_TURN))["dentistry"]

    assert (dentistry["state"], dentistry["keys"]) == ("ready", HEALTH_KEYS)


def test_a_register_is_compiled_in_the_last_second_when_no_other_stage_may_start(registers_vault, monkeypatch) -> None:
    from evermatter import request_budget

    _save_ties(registers_vault, HEALTH_TIES)
    skipped = request_budget.skipped_at_deadline
    budget = request_budget.RequestBudget(seconds=50)

    def late(stage, **kwargs):
        if stage == "working_set.registers":
            # The time left stands still from here, so that a slow machine changes nothing.
            monkeypatch.setattr(request_budget.RequestBudget, "remaining", lambda _self: 0.9)
        return skipped(stage, **kwargs)

    monkeypatch.setattr(request_budget, "skipped_at_deadline", late)
    token = request_budget.set_current(budget)
    try:
        packet = _activate(registers_vault, DENTAL_TURN)
    finally:
        request_budget.reset_current(token)

    assert _registers(packet)["dentistry"]["keys"] == HEALTH_KEYS


@pytest.mark.parametrize(("seconds", "reserve"), ((60, 0.5), (6, 0.5), (3, 0.25)))
def test_the_registers_ask_for_half_a_second_or_a_twelfth_of_a_smaller_budget(seconds, reserve) -> None:
    from evermatter import request_budget

    assert request_budget.registers_reserve() == 0.0
    token = request_budget.set_current(request_budget.RequestBudget(seconds=seconds))
    try:
        assert request_budget.registers_reserve() == pytest.approx(reserve)
    finally:
        request_budget.reset_current(token)
