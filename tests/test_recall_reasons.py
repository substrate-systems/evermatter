"""Each note lead, rule in force, position and followed link says why it is in the reply, and only what was established."""

import json
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import INSIGHTS, _built, _write
from test_governance_egress import _external
from test_standing_rules import _recall_over_mcp
from test_working_set_withheld_twins import _withhold

from evermatter import lexstore, recall_reasons, recall_summary

ASKED = "What does the pottery firing schedule need before the blue glaze?"
NAMED = {"reason": "named", "of": "pottery firing schedule"}


def _note(vault: Path, name: str, title: str, body: str, front: str = "") -> str:
    return _write(vault, f"{INSIGHTS}/{name}.md", f"---\ntype: insight\nstatus: active\n{front}---\n\n# {title}\n\n{body}")


def _pottery(vault: Path) -> dict[str, str]:
    """A page that the message names, a page with a rule that links it, and a linked page with a position."""
    notes = {
        "celadon": _note(
            vault, "celadon", "Slow cooling", "- [preference] I prefer a slow cool for celadon (2026-03-02) ^slow-cool\n",
        ),
        "pottery": _note(vault, "pottery", "Pottery firing schedule", "The pottery fires on weekdays. See [[Slow cooling]].\n"),
        "resting": _note(
            vault, "resting", "Blue glaze rest times",
            "What needs rest before the blue glaze. Part of [[Pottery firing schedule]].\n\n"
            "- [constraint] Bisque ware rests a full day before the blue glaze (2026-03-01) ^rest\n",
        ),
    }
    return notes


def _packet(vault: Path, monkeypatch: pytest.MonkeyPatch, turn: str = ASKED, caller=None, **kwargs) -> dict:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    asked = {"turn": turn, "max_chars": 8000, **kwargs}
    return _activate(vault, **asked) if caller is None else _activate(vault, caller, **asked)


def _leads(packet: dict) -> dict[str, dict]:
    """Every note lead by its page's path."""
    return {
        item.get("path") or item.get("source_ref"): item
        for item in [*packet["turn_slice"]["items"], *packet["task_context"]["candidates"]]
    }


def _parts(packet: dict) -> list[dict]:
    candidates = packet["task_context"]["candidates"]
    return [
        *packet["turn_slice"]["items"], *candidates, *(link for item in candidates for link in item.get("links") or ()),
        *packet["standing_rules"]["items"], *packet["positions"]["items"],
    ]


def test_a_page_that_the_message_names_says_which_words_name_it(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    notes = _pottery(vault)
    lead = _leads(_packet(vault, monkeypatch))[notes["pottery"]]
    assert lead["because"] == NAMED


def test_a_page_reached_by_its_other_name_is_named_by_it(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _note(vault, "kiln", "Firing chamber", "It holds forty bowls and stays warm.\n", 'aliases: ["Old Bertha"]\n')
    lead = _leads(_packet(vault, monkeypatch, "Is Old Bertha still warm with forty bowls?"))[path]
    assert lead["because"] == {"reason": "named", "of": "old bertha"}


def test_a_page_that_only_shares_a_common_word_is_not_named(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _note(vault, "walls", "Dry stone walls", "A dry wall stands without mortar.\n")
    packet = _packet(vault, monkeypatch, "how long does the blue glaze need to dry?")
    assert _leads(packet)[path]["because"] == {"reason": "words", "of": ["dry"]}


def test_a_rule_belongs_to_the_page_that_the_message_names(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Its own words are among the message's too, and the stronger reason stands alone."""
    notes = _pottery(vault)
    packet = _packet(vault, monkeypatch)
    [rule] = packet["standing_rules"]["items"]
    leads = _leads(packet)
    assert rule["because"] == {"reason": "belongs", "of": leads[notes["pottery"]]["ref"]}
    assert leads[notes["resting"]]["because"] == rule["because"]


def test_a_rule_that_only_its_words_reach_says_the_words(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _note(vault, "resting", "Blue glaze rest times", "- [constraint] Bisque ware rests a full day before the blue glaze ^rest\n")
    [rule] = _packet(vault, monkeypatch, "Which rest times does the blue glaze need?")["standing_rules"]["items"]
    assert rule["shares_turn_terms"] and rule["because"] == {"reason": "words", "of": ["rest", "blue", "glaze"]}


def test_a_position_and_a_link_belong_to_the_page_that_the_message_names(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    notes = _pottery(vault)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    packet = _packet(vault, monkeypatch)
    lead = next(item for item in packet["task_context"]["candidates"] if item["source_ref"] == notes["pottery"])
    [link] = [link for link in lead["links"] if link["title"] == "Slow cooling"]
    [position] = packet["positions"]["items"]
    assert link["because"] == position["because"] == {"reason": "belongs", "of": lead["ref"]}


def test_a_link_that_the_message_names_is_named_and_one_that_nothing_ties_says_nothing(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    for name, title in (("ramp", "Loading ramp"), ("sieve", "Brass sieve")):
        _note(vault, name, title, "Notes on a different subject entirely.\n")
    lead = _note(vault, "delivery", "Clay delivery", "Crates of stoneware clay arrive. See [[Loading ramp]] and [[Brass sieve]].\n")
    packet = _packet(vault, monkeypatch, "Do stoneware crates arrive at the loading ramp?")
    [held] = [item for item in packet["task_context"]["candidates"] if item["source_ref"] == lead]
    links = {link["title"]: link.get("because") for link in held["links"]}
    assert links == {"Loading ramp": {"reason": "named", "of": "loading ramp"}, "Brass sieve": None}


def test_a_name_across_two_clauses_is_no_name() -> None:
    assert recall_reasons._Message("It is blue. Glaze it now").naming(["Blue glaze"]) is None  # noqa: SLF001
    assert recall_reasons._Message("Is the blue glaze's tin empty?").naming(["Blue glaze"]) == "blue glaze's"  # noqa: SLF001


def test_a_reason_never_points_at_a_withheld_page(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The owner reads that a note belongs to a page; a guest who may not see that page reads only the shared words."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    _pottery(vault)
    # A product's page, because the index keeps its neighbours: with a policy in force no lead lists its links.
    product = _write(
        vault, "Knowledge Base/Products/Glaze booth.md", "---\ntype: note\nstatus: active\n---\n\n# Glaze booth\n\nIt sprays.\n",
    )
    resting = _note(
        vault, "resting", "Blue glaze rest times",
        "What needs rest before the blue glaze. Part of [[Glaze booth]].\n\n"
        "- [constraint] Bisque ware rests a full day before the blue glaze (2026-03-01) ^rest\n",
    )
    _withhold(vault, product, ceiling=0)
    turn = "What does the glaze booth need before the blue glaze?"
    owner = _packet(vault, monkeypatch, turn)
    guest = _packet(vault, monkeypatch, turn, caller=_external())
    hidden = _leads(owner)[product]["ref"]
    assert _leads(owner)[resting]["because"] == {"reason": "belongs", "of": hidden}, "control: the owner's reason names it"
    assert guest["standing_rules"]["items"][0]["because"]["reason"] == "words", guest["standing_rules"]
    reasons = [part["because"] for part in _parts(guest) if "because" in part]
    assert reasons, "control: the guest's reply holds reasons"
    assert hidden not in json.dumps(guest) and {reason["reason"] for reason in reasons} == {"words"}, reasons


def test_a_reply_without_details_is_the_same_with_and_without_reasons(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The size that an agent's reply may take is measured on this form, so a reason pushes nothing out of it."""
    _pottery(vault)
    packet = _packet(vault, monkeypatch)
    assert any("because" in part for part in _parts(packet))
    bare = json.loads(json.dumps(packet))
    for part in _parts(bare):
        part.pop("because", None)
    assert recall_summary.project(packet) == recall_summary.project(bare)
    assert "because" not in json.dumps(_recall_over_mcp(monkeypatch, ASKED))


def test_a_fault_in_the_reasons_costs_nothing_else(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _pottery(vault)
    told = _packet(vault, monkeypatch)

    def fails(*args, **kwargs):
        raise RuntimeError("no reasons")

    monkeypatch.setattr(recall_reasons, "_Reasons", fails)
    bare = _packet(vault, monkeypatch)
    for part in _parts(told):
        part.pop("because", None)
    assert [part["ref"] for part in _parts(bare) if "ref" in part] == [part["ref"] for part in _parts(told) if "ref" in part]
    assert "because" not in json.dumps(bare)
