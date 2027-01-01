"""A saved line of any category that fits the message stands in recall's first reply, in the `fitting_lines` block.

The vault, the catalogue, the lexical index, the stored vectors, egress and the final guard are real. The encoder is
planted: each text has the similarity to the message that a case gives it, and any other text is near it by chance alone.
"""

from __future__ import annotations

import asyncio
import io
import json
from collections.abc import Collection, Mapping
from datetime import UTC, date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from test_activate_context_maps import _activate
from test_activation_related_pages import FINGERPRINT, _random_unit, _toward_turn
from test_activation_signature_evidence import _plant_background
from test_context_catalogue import _built, _page, _write
from test_context_views import OWNER
from test_governance_egress import _external
from test_working_set_withheld_twins import _withhold

from evermatter import (
    activation_conventions,
    bm25,
    context_task,
    context_views,
    embeddings,
    fitting_lines,
    lexstore,
    positions,
    readiness,
    recall_space,
    record_currency,
    request_budget,
    semantic_index,
    semantic_language_registry,
    served_context,
    standing_rules,
    unit_corrections,
    working_set,
    working_set_runtime,
)
from evermatter._hooks import evermatter_retrieve_nudge as hook
from evermatter.governance import egress, principal

TURN = "I need clay"
USEFUL = "Ring Harbour Ceramics before noon, or the trip for clay is wasted (2026-03-04)"
SUPPLIERS = (
    "What each supplier of the workshop sells and when its counter is open.\n\n"
    "- [fact] The timber yard closes for lunch ^timber\n\n"
    "The glass merchant sends a price list each spring and keeps frames in stock.\n\n"
    f"- [{{category}}] {USEFUL} ^clay-trip\n\n"
    "- [fact] The glass merchant takes cards only ^glass\n"
)
PAGE_NEAR = 0.6


@pytest.fixture(autouse=True)
def _roomy_deadlines(monkeypatch: pytest.MonkeyPatch) -> None:
    # Which lines a recall serves is under test here, not how fast.
    monkeypatch.setattr(unit_corrections, "REPLACEMENT_SECONDS", 30.0)
    monkeypatch.setattr(request_budget, "FITTING_LINES_MAX_SECONDS", 30.0)


def _library(
    vault: Path, monkeypatch: pytest.MonkeyPatch, pages: Mapping[str, str], near: Mapping[str, float],
    *, unstored: Collection[str] = (),
) -> dict[str, str]:
    """Write `pages` among others, index them, and plant the vectors; returns each page's path by its name.

    Every page of `pages` is near the message as a whole, so each is a lead. A line has the similarity of the first key
    of `near` that its text holds. A page in `unstored` has its chunk's vector and none of its lines'.
    """
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    paths = {name: _page(vault, name, body=body) for name, body in pages.items()}
    background = [str(page.relative_to(vault)) for page in _plant_background(vault)]

    def encode(texts: list[str]) -> np.ndarray:
        return np.vstack([
            next((_toward_turn(score) for part, score in near.items() if part in text), _random_unit(text)) for text in texts
        ])

    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "embed_activation_passages", encode)
    monkeypatch.setattr(embeddings, "embed_activation_passages_if_loaded", encode)
    monkeypatch.setattr(embeddings, "activation_fingerprint", lambda: FINGERPRINT)
    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", lambda text: _toward_turn(1.0))
    monkeypatch.setattr(readiness, "should_defer", lambda component: False)
    monkeypatch.setattr(recall_space, "resident_fingerprint", lambda model: FINGERPRINT)
    index = embeddings.get_embedding_index(vault)
    for rel in background:
        index.upsert_file(rel, ["background chunk"], _random_unit(rel)[None, :], 1.0)
    for name, rel in paths.items():
        index.upsert_file(rel, ["page chunk"], _toward_turn(PAGE_NEAR)[None, :], 1.0)
        state = semantic_index.selected_parent_index_state(vault, rel)
        if name not in unstored and state.occurrences:
            index.upsert_semantic_units(state, encode([one.content for one in state.occurrences]), 1.0)
    index.all_vectors()
    lexstore.ensure_fresh(vault)
    _built(vault).close()
    working_set_runtime.reset_caches_for_tests()
    return paths


def _recall_over_mcp(monkeypatch: pytest.MonkeyPatch, turn: str = TURN, caller: Any = None) -> dict[str, Any]:
    """`activate_context` through the built MCP server's handler, with its default compact reply and the planted encoder."""
    from evermatter import server as server_module

    monkeypatch.setattr(server_module, "load_dotenv", lambda *a, **k: None)
    with monkeypatch.context() as quiet:
        for name in ("EVERMATTER_DISABLE_EMBEDDINGS", "EVERMATTER_DISABLE_RELEVANCE_CHECK", "EVERMATTER_DISABLE_FILE_WATCHER"):
            quiet.setenv(name, "1")
        mcp = server_module.build_server(require_auth=False)
    with principal.request_scope(caller or principal.owner_principal(surface="mcp")):
        result = asyncio.run(mcp.call_tool("activate_context", {"turn": turn}, run_middleware=False))
    payload = result.structured_content
    if isinstance(payload, dict):
        return payload.get("result", payload) if set(payload) == {"result"} else payload
    return json.loads(result.content[0].text)


def _after_compile(monkeypatch: pytest.MonkeyPatch, change) -> None:
    """Run `change` once the block is compiled and before terminal egress decides it, as a policy edit could."""
    compile_block = fitting_lines.compile_block

    def compile_then_change(*args, **kwargs):
        block = compile_block(*args, **kwargs)
        change()
        return block

    monkeypatch.setattr(fitting_lines, "compile_block", compile_then_change)


def _texts(packet: Mapping[str, Any]) -> list[str]:
    return [item["text"] for item in packet["fitting_lines"]["items"]]


def _others(packet: Mapping[str, Any]) -> dict[str, Any]:
    """Every block of a packet beside this one, without the id of the response and the length of the whole."""
    others = {name: block for name, block in packet.items() if name not in {"fitting_lines", "served_context_id"}}
    return others | {"budget": {name: size for name, size in packet["budget"].items() if name != "serialized_chars"}}


# --------------------------------------------------------------------------- #
# What fits
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("category", ["fact", "errand-lore"], ids=["a-shipped-category", "a-category-the-owner-made"])
def test_a_useful_line_on_a_broader_page_reaches_the_first_reply(
    vault: Path, monkeypatch: pytest.MonkeyPatch, category: str,
) -> None:
    """The reply named the page on suppliers, and the one line that helps stayed on it, unread."""
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", category)}, {"Harbour Ceramics": 0.5})

    reply = _recall_over_mcp(monkeypatch)

    block = reply["fitting_lines"]
    assert next(iter(block)) == "about"
    assert (block["state"], block["supersession"], block["omitted"]) == ("ready", "checked", 0)
    [item] = block["items"]
    assert item["ref"].endswith("/workshop-suppliers.md#clay-trip")
    assert {key: value for key, value in item.items() if key != "ref"} == {
        "category": category.replace("-", "_"), "text": USEFUL.partition(" (2026")[0], "title": "workshop-suppliers", "date": "2026-03-04",
    }
    names = list(reply)
    assert names.index("standing_rules") + 1 == names.index("fitting_lines")


def test_a_reply_that_also_names_a_project_still_shows_the_line(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A project in the turn slice has no page of its own, and reading its path took the whole block away."""
    _write(
        vault, "Knowledge Base/_Schema/project-keys.yaml",
        "projects:\n  clay: {folder: Clay, category: domain, domain: crafts}\n",
    )
    _page(vault, "kiln-log", "projects: [clay]\n", body="The kiln needs two days to cool.\n")
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {"Harbour Ceramics": 0.5})

    reply = _activate(vault, turn=TURN)

    assert [item["ref"] for item in reply["turn_slice"]["items"] if "path" not in item] == ["project:clay"]
    assert any(text.startswith("Ring Harbour Ceramics") for text in _texts(reply))


def test_a_message_on_a_subject_with_nothing_saved_gets_no_line(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Shared uncommon words let in lines that had nothing to do with the message: a line that has a score needs its score."""
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {})

    packet = _activate(vault, turn="Did anyone book the trip to the clay army?", max_chars=8000)

    assert "workshop-suppliers" in [item["title"] for item in packet["turn_slice"]["items"]], "the page was reached"
    assert packet["fitting_lines"] == {"state": "empty", "supersession": "checked", "items": [], "omitted": 0}


def test_an_empty_block_takes_no_room_in_a_compact_reply(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {})

    assert "fitting_lines" not in _recall_over_mcp(monkeypatch)


def test_a_compact_reply_says_that_the_lines_could_not_be_read(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {"Harbour Ceramics": 0.5})
    monkeypatch.setattr(fitting_lines, "_ranked", lambda *args, **kwargs: 1 / 0)

    block = _recall_over_mcp(monkeypatch)["fitting_lines"]

    assert (block["state"], block["reason"], block["items"]) == ("unavailable", "failed", [])


def test_an_install_without_an_encoder_ranks_by_words_and_reports_no_gap(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two shared words that are not common stand in for a score by meaning, and one does not."""
    _library(vault, monkeypatch, {
        "workshop-suppliers": "Suppliers.\n\n- [fact] Harbour sells clay by the trolley ^both\n\n- [fact] Clay dries slowly ^one\n",
    }, {})
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")

    packet = _activate(vault, turn="Is a trolley of clay enough?", max_chars=8000)

    assert packet["fitting_lines"]["state"] == "ready"
    assert _texts(packet) == ["Harbour sells clay by the trolley"]


def test_a_failed_lane_is_named_even_when_links_still_load() -> None:
    """The first reason stayed, so a block that needs no link read a failed discovery as a complete one."""
    reach = context_task.Reach()
    reach.stop("links_loading")
    assert (reach.gap(), reach.gap(links=False)) == ("links_loading", None)
    reach.stop("lane_failed")
    assert (reach.gap(), reach.gap(links=False)) == ("lane_failed", "lane_failed")


def test_the_block_holds_two_lines_a_page_and_six_in_all_and_counts_the_rest(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = {
        f"clay-shelf-{page}": "Shelf.\n\n" + "\n\n".join(f"- [tip] Clay note {page}{line} on the bags ^n{line}" for line in range(3))
        for page in range(4)
    }
    near = {f"Clay note {page}{line}": 0.9 - 0.1 * page - 0.01 * line for page in range(4) for line in range(3)}
    _library(vault, monkeypatch, pages, near)

    block = _activate(vault, turn=TURN, max_chars=8000)["fitting_lines"]

    assert [item["text"][10:12] for item in block["items"]] == ["00", "01", "10", "11", "20", "21"]
    assert block["omitted"] == 6


def test_the_slots_that_stay_free_go_to_the_next_lines_of_the_same_page(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """One page held three lines that fit, and the third stayed out although four slots were free."""
    counts = {"clay-shelf-0": 5, "clay-shelf-1": 1, "clay-shelf-2": 2}
    pages = {name: "Shelf.\n\n" + "\n\n".join(f"- [tip] Clay note {name[-1]}{line} on the bags ^n{line}" for line in range(count))
             for name, count in counts.items()}
    near = {f"Clay note {name[-1]}{line}": 0.9 - 0.1 * int(name[-1]) - 0.01 * line for name, count in counts.items() for line in range(count)}
    _library(vault, monkeypatch, pages, near)

    block = _activate(vault, turn=TURN, max_chars=8000)["fitting_lines"]

    assert [item["text"][10:12] for item in block["items"]] == ["00", "01", "10", "20", "21", "02"]
    assert block["omitted"] == 2


def test_above_the_row_limit_the_best_pages_keep_their_rows(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The rows come by path, so a page late in the alphabet lost its line however well it ranked."""
    paths = _library(vault, monkeypatch, {
        "a-shelf": "Shelf.\n\n- [tip] Clay lies on the shelf ^a\n", "z-river": "River.\n\n- [tip] Clay comes from the river ^z\n",
    }, {"Clay": 0.9})
    monkeypatch.setattr(fitting_lines, "ROWS_RANKED", 1)
    message = working_set.MessageReading(text=TURN, meaning="ready", vector=_toward_turn(1.0), floor=lambda lines: 0.1)

    for first, second in (("z-river", "a-shelf"), ("a-shelf", "z-river")):
        with principal.request_scope(OWNER):
            block = fitting_lines.compile_block(
                vault, context_views.CallerView.current(vault, principal=OWNER), reach=[paths[first], paths[second]], message=message, shown=())
        assert [item["title"] for item in block["items"]] == [first]


@pytest.mark.parametrize(("message", "line", "words"), [
    ("陶土袋", "陶土袋を買う", 1),
    ("セラミックの販売店", "セラミックを買う", 1),
    ("陶土の販売店", "陶土を販売する", 2),
    ("clay trolley clay", "A trolley of clay", 2),
], ids=["pairs-of-one-word", "a-long-word", "two-words", "words-with-spaces"])
def test_the_pieces_of_one_word_count_once(message: str, line: str, words: int) -> None:
    """A script without spaces is indexed in overlapping pairs, so one shared word passed for two."""
    units = bm25.token_units(working_set_runtime.content_words(message), query=True)
    stems = {stem for unit in units for stem in (bm25.run_content_stems(unit.stems) if unit.run else unit.stems)}

    assert fitting_lines._shared_words(units, stems & set(working_set_runtime.content_stems(line)), stems) == words


def test_a_line_that_does_not_fit_the_budget_is_left_out_whole(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    long_line = "Clay from the river bank " + "needs another sieve and " * 20 + "a week of rest"
    _library(vault, monkeypatch, {
        "river-clay": f"River.\n\n- [tip] {long_line} ^long\n\n- [tip] Clay from the shop is ready to use ^short\n",
    }, {"river bank": 0.9, "from the shop": 0.5})
    _write(vault, "Knowledge Base/_Schema/activation-conventions.yaml",
           "schema_version: 1\nbudgets:\n  fitting_lines_max_chars: 300\n")

    block = _activate(vault, turn=TURN, max_chars=8000)["fitting_lines"]

    assert [item["text"] for item in block["items"]] == ["Clay from the shop is ready to use"]
    assert block["omitted"] == 1
    assert fitting_lines.chars(block["items"]) <= 300


# --------------------------------------------------------------------------- #
# What a line is, and whether it is current
# --------------------------------------------------------------------------- #


def test_a_rule_in_force_on_a_named_page_stands_once(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The block must neither repeat a rule that the rules block shows nor change that block."""
    _library(vault, monkeypatch, {
        "clay-orders": "Orders.\n\n- [decision] We order clay from Harbour Ceramics only ^rule\n\n- [tip] Clay orders need two days ^tip\n",
    }, {"Harbour Ceramics": 0.9, "two days": 0.5})
    turn = "What about clay-orders?"

    packet = _activate(vault, turn=turn, max_chars=8000)
    _write(vault, "Knowledge Base/_Schema/activation-conventions.yaml",
           "schema_version: 1\nbudgets:\n  fitting_lines_max_chars: 0\n")
    without = _activate(vault, turn=turn, max_chars=8000)

    assert [item["text"] for item in packet["standing_rules"]["items"]] == ["We order clay from Harbour Ceramics only"]
    assert packet["standing_rules"] == without["standing_rules"]
    assert _texts(packet) == ["Clay orders need two days"]
    assert (without["fitting_lines"]["state"], without["fitting_lines"]["reason"]) == ("unavailable", "disabled")


def test_a_rule_that_the_rules_block_did_not_show_is_marked_as_in_force(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library(vault, monkeypatch, {
        "clay-orders": "Orders.\n\n- [decision] We order clay from Harbour Ceramics only ^rule\n",
    }, {"Harbour Ceramics": 0.9})
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")

    packet = _activate(vault, turn=TURN, max_chars=8000)

    assert packet["standing_rules"]["items"] == []
    [item] = packet["fitting_lines"]["items"]
    assert item["rule_in_force"] is True
    assert fitting_lines.item_line(item).startswith("- decision, rule in force (")


@pytest.mark.parametrize("state", ["starts-later", "its-change-ran-out"])
def test_a_rule_that_does_not_hold_or_may_not_hold_is_not_marked_as_in_force(
    vault: Path, monkeypatch: pytest.MonkeyPatch, state: str,
) -> None:
    """Its words say so in front, and the mark beside them said the opposite."""
    later, ended = ((date.today() + timedelta(days=days)).isoformat() for days in (9, -2))
    rule = "We order clay from Harbour Ceramics only"
    body = {
        "starts-later": f"## Decision\n- id: rule\n- as_of: {later}\n\n{rule}\n",
        "its-change-ran-out": f"- [decision] {rule} ^rule\n\n## Decision\n- id: pause\n- as_of: 2026-01-01\n- until: {ended}\n"
                              "- relations: supersedes: [[#rule]]\n\nNo orders at all.\n",
    }[state]
    _library(vault, monkeypatch, {"clay-orders": f"Orders.\n\n{body}"}, {"Harbour Ceramics": 0.9})
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")

    [item] = _activate(vault, turn=TURN, max_chars=8000)["fitting_lines"]["items"]

    assert item["text"].startswith("[Not in force before" if state == "starts-later" else "[Not confirmed in force")
    assert item["text"].endswith(rule)
    assert "rule_in_force" not in item and "rule in force" not in fitting_lines.item_line(item).partition("[Not")[0]


@pytest.mark.parametrize("days", [-1, 1], ids=["behind-the-server", "ahead-of-the-server"])
def test_a_line_ends_on_the_owners_day(vault: Path, monkeypatch: pytest.MonkeyPatch, days: int) -> None:
    """Where the owner's day is another than the server's, one reply read its lines on two days."""
    owners = date.today() + timedelta(days=days)
    last = min(owners, date.today()).isoformat()
    _library(vault, monkeypatch, {
        "clay-orders": f"Orders.\n\n## Finding\n- id: offer\n- until: {last}\n\nHarbour Ceramics sells clay at half price.\n",
    }, {"half price": 0.9})
    monkeypatch.setattr(record_currency, "owner_day", lambda _root: record_currency.Day(owners, UTC))

    packet = _activate(vault, turn=TURN, max_chars=8000)

    assert bool(_texts(packet)) is (days < 0), "the line holds to the end of its last day where the owner is"


def test_a_category_that_is_also_a_position_is_not_marked_as_a_rule(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The positions block frames such a line as a view, so this block must not call it a rule in force."""
    registry = semantic_language_registry.core_registry()
    unit_has = type(registry).unit_has
    monkeypatch.setattr(type(registry), "unit_has", lambda self, unit, trait: trait == positions.TRAIT or unit_has(self, unit, trait))
    monkeypatch.setattr(fitting_lines, "shown_refs", lambda packet: set())
    _library(vault, monkeypatch, {
        "clay-orders": "Orders.\n\n- [decision] We order clay from Harbour Ceramics only ^rule\n",
    }, {"Harbour Ceramics": 0.9})

    [item] = _activate(vault, turn=TURN, max_chars=8000)["fitting_lines"]["items"]

    assert "rule_in_force" not in item


def test_only_the_later_line_of_a_corrected_one_is_served(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library(vault, monkeypatch, {
        "clay-prices": "Prices.\n\n- [fact] Clay costs nine crowns a bag ^old\n\n"
                       "## Finding\n- id: new\n- relations: supersedes: [[#old]]\n\nClay costs twelve crowns a bag.\n",
    }, {"nine crowns": 0.9, "twelve crowns": 0.5})

    packet = _activate(vault, turn=TURN, max_chars=8000)

    assert _texts(packet) == ["Clay costs twelve crowns a bag."]


def test_a_line_whose_check_was_cut_is_served_as_unchecked(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {"Harbour Ceramics": 0.5})

    monkeypatch.setattr(unit_corrections, "replaced_units", lambda *args, **kwargs: None)

    block = _recall_over_mcp(monkeypatch)["fitting_lines"]

    assert (len(block["items"]), block["supersession"]) == (1, "unchecked")


def test_a_line_saved_a_moment_ago_is_served_and_the_block_says_what_it_did_not_read(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A line has no stored vector until the next embedding pass; two distinguishing words admit it meanwhile."""
    _library(vault, monkeypatch, {
        "kiln-log": "Log.\n\n- [fact] The trolley of clay stands behind the kiln ^fresh\n\n- [fact] Clay dries slowly ^other\n",
    }, {}, unstored={"kiln-log"})
    turn = "Where is the trolley with the clay?"

    packet = _activate(vault, turn=turn, max_chars=8000)
    monkeypatch.setattr(fitting_lines, "compile_block", lambda *args, **kwargs: None)
    without = _activate(vault, turn=turn, max_chars=8000)

    assert _texts(packet) == ["The trolley of clay stands behind the kiln"]
    assert (packet["fitting_lines"]["state"], packet["fitting_lines"]["reason"]) == ("partial", "meaning_unread")
    assert packet["task_context"] == without["task_context"]


def test_a_step_of_a_procedure_that_nobody_approved_says_so(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recall kept the step out of `methods` and never said that the person wrote it."""
    category = working_set.method_unit_categories(vault)[0]
    _library(vault, monkeypatch, {
        "clay-mixing": f"Mixing.\n\n- [{category}] Wedge the clay forty times before it rests ^wedge\n",
    }, {"forty times": 0.9})

    packet = _activate(vault, turn=TURN, max_chars=8000)

    [item] = packet["fitting_lines"]["items"]
    assert (item["category"], item["approval"]) == (category, "unapproved")
    assert packet["task_context"]["methods"]["items"] == []


def test_a_line_that_turned_out_wrong_says_so(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library(vault, monkeypatch, {
        "clay-firing": "Firing.\n\n## Prediction\n- verdict: refuted\n\nClay from Harbour Ceramics survives a fast firing.\n",
    }, {"Harbour Ceramics": 0.9})

    packet = _activate(vault, turn=TURN, max_chars=8000)

    [item] = packet["fitting_lines"]["items"]
    assert item["verdict"] == "refuted"
    assert ", refuted (" in hook._format_fitting_lines_block(packet["fitting_lines"])
    # The short reply is what a connector sends unless it is asked for more.
    assert [line["verdict"] for line in _recall_over_mcp(monkeypatch)["fitting_lines"]["items"]] == ["refuted"]


# --------------------------------------------------------------------------- #
# Who gets it, and what it may change
# --------------------------------------------------------------------------- #


def test_a_caller_without_full_source_access_gets_the_reply_of_before(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The ranking reads figures of the whole catalogue, which a limited caller must not be able to observe."""
    paths = _library(
        vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {"Harbour Ceramics": 0.5})
    _withhold(vault, paths["workshop-suppliers"], ceiling=2)

    monkeypatch.setattr(fitting_lines, "_compile", lambda *args, **kwargs: pytest.fail("read for a limited caller"))
    packet = _activate(vault, _external(), turn=TURN, max_chars=8000)
    monkeypatch.setattr(fitting_lines, "compile_block", lambda *args, **kwargs: None)
    without = _activate(vault, _external(), turn=TURN, max_chars=8000)

    assert "fitting_lines" not in packet
    assert packet["budget"] == without["budget"]
    assert _others(packet) == _others(without)


@pytest.mark.parametrize("broken", ["_ranked", "_scores", "_served"])
def test_a_fault_in_the_block_leaves_every_other_block(vault: Path, monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {"Harbour Ceramics": 0.5})
    served = _activate(vault, turn=TURN, max_chars=8000)

    def fault(*args, **kwargs):
        raise RuntimeError("injected")

    monkeypatch.setattr(fitting_lines, broken, fault)
    faulted = _activate(vault, turn=TURN, max_chars=8000)

    assert faulted["fitting_lines"] == {
        "state": "unavailable", "supersession": "unchecked", "reason": "failed", "items": [], "omitted": 0,
    }
    assert _others(faulted) == _others(served)


def test_a_block_that_runs_out_of_time_changes_nothing_that_the_reply_says(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A cut of this block is its own state: the limits of the reply speak of the other blocks alone."""
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {"Harbour Ceramics": 0.5})

    with request_budget.window(60):
        served = _activate(vault, turn=TURN, max_chars=8000)
    monkeypatch.setattr(request_budget, "FITTING_LINES_MAX_SECONDS", 0.0)
    with request_budget.window(60):
        late = _activate(vault, turn=TURN, max_chars=8000)

    assert (late["fitting_lines"]["state"], late["fitting_lines"]["reason"]) == ("unavailable", "budget")
    assert _others(late) == _others(served)


def test_a_page_withheld_while_the_reply_is_made_shows_no_line(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _library(vault, monkeypatch, {
        "workshop-suppliers": SUPPLIERS.replace("{category}", "fact"),
        "clay-orders": "Orders.\n\n- [decision] Clay is ordered on Mondays ^rule\n",
    }, {"Harbour Ceramics": 0.5})
    classify = egress.classify_units

    def withheld_since(root, units, **kwargs):
        verdicts = classify(root, units, **kwargs)
        return [egress.UNIT_WITHHELD_SILENTLY if unit["provenance"]["path"] == paths["workshop-suppliers"] else verdict
                for unit, verdict in zip(units, verdicts, strict=True)]

    _after_compile(monkeypatch, lambda: monkeypatch.setattr(egress, "classify_units", withheld_since))

    packet = _activate(vault, turn="What about clay-orders?", max_chars=8000)

    assert packet["fitting_lines"] == {
        "state": "unavailable", "supersession": "unchecked", "reason": "guard", "items": [], "omitted": 0,
    }
    assert [item["text"] for item in packet["standing_rules"]["items"]] == ["Clay is ordered on Mondays"]
    assert packet["turn_slice"]["items"] and packet["map"]


def test_full_access_lost_while_the_reply_is_made_drops_only_this_block(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {"Harbour Ceramics": 0.5})
    full = context_task.full_source_access
    guard = fitting_lines.guard_block

    def guard_without_access(root, caller, block):
        with monkeypatch.context() as lost:
            lost.setattr(context_task, "full_source_access", lambda *args, **kwargs: False)
            return guard(root, caller, block)

    monkeypatch.setattr(fitting_lines, "guard_block", guard_without_access)

    packet = _activate(vault, turn=TURN, max_chars=8000)

    assert context_task.full_source_access is full
    assert "fitting_lines" not in packet
    assert packet["task_context"]["candidates"]


# --------------------------------------------------------------------------- #
# The record and the hook
# --------------------------------------------------------------------------- #


def test_the_record_of_a_reply_holds_the_refs_of_its_lines_and_no_text(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _library(vault, monkeypatch, {"workshop-suppliers": SUPPLIERS.replace("{category}", "fact")}, {"Harbour Ceramics": 0.5})

    packet = _activate(vault, turn=TURN, max_chars=8000)
    with principal.request_scope(OWNER):
        record = served_context.read(vault, served_context_id=packet["served_context_id"])["record"]

    assert record["fitting_lines"] == {
        "state": "ready", "supersession": "checked", "refs": [item["ref"] for item in packet["fitting_lines"]["items"]],
    }
    assert "Harbour Ceramics" not in json.dumps(record)


def test_the_hook_shows_the_lines_after_the_rules_and_says_what_is_missing() -> None:
    """The hook writes each line as the service counts it, so a bound that the service kept holds here too."""
    item = {
        "category": "tip", "text": "Soak the clay overnight", "title": "Clay log", "date": "2026-03-04",
        "review_due": "2026-05-01", "rule_in_force": True, "approval": "unapproved", "verdict": "qualified",
        "ref": "evermatter://vault/log.md#soak",
    }
    block = {
        "about": fitting_lines.ABOUT, "state": "partial", "supersession": "unchecked", "reason": "meaning_unread",
        "items": [item], "omitted": 2,
    }
    rule = {"text": "Ask first.", "ref": "evermatter://vault/log.md#ask", "title": "Clay log", "replaced": None}
    packet = {
        "fitting_lines": block, "map": {"state": "ready", "items": []},
        "standing_rules": {"about": standing_rules.ABOUT, "state": "ready", "supersession": "checked", "items": [rule]},
    }

    assert hook._format_fitting_lines_block(block).splitlines() == [
        f"- lines that may fit (supersession unchecked): {fitting_lines.ABOUT}",
        fitting_lines.item_line(item),
        "- lines that may fit: 2 more not shown; partial (meaning_unread)",
    ]
    assert fitting_lines.item_line(item) == (
        "- tip, rule in force, procedure unapproved, qualified (2026-03-04, Clay log): Soak the clay overnight "
        "(review due 2026-05-01) "
        "[evermatter://vault/log.md#soak]"
    )
    text, _whole, _shown = hook._format_map_with_slice(packet, 9000, "")
    assert text.index("Ask first.") < text.index("lines that may fit")
    assert hook._format_fitting_lines_block({**block, "state": "empty", "items": []}) == ""
    assert hook._FITTING_LINES_MAX_CHARS == activation_conventions.BUDGET_BOUNDS["fitting_lines_max_chars"][1]


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_the_lines_leave_the_hooks_text_before_anything_else_does(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path, client: str,
) -> None:
    """The lines went onto a full text, and the client's cap then replaced the whole context with "did not fit"."""
    lines = [{"category": "tip", "text": f"Lesson {n}: " + "let the clay rest – " * 12, "title": "Clay log", "ref": f"evermatter://vault/log.md#{n}"}
             for n in range(6)]
    packet = {
        "abstained": False, "map": {"state": "ready", "generation": "g", "description": "Topics.", "items": []},
        "turn_slice": {"state": "ready", "items": [{"title": "Clay log", "ref": "evermatter://vault/log.md", "kind": "page"}]},
        "task_context": {"state": "ready", "candidates": [], "methods": {"items": []}},
        "standing_rules": {"about": "r" * 800, "state": "ready", "supersession": "checked", "items": [
            {"text": "Ask first.", "ref": "evermatter://vault/log.md#ask", "title": "Clay log", "replaced": None}]},
    }
    for name in ("HOME", "USERPROFILE", "EVERMATTER_HOOK_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("EVERMATTER_RETRIEVE_INJECT", "working_set")

    def shown(packet: dict[str, Any]) -> str:
        monkeypatch.setattr(hook, "_gather_packet_with_lane", lambda *args, **kwargs: (json.loads(json.dumps(packet)), "http"))
        event = {"hook_event_name": "UserPromptSubmit", "prompt": "how long must the clay rest", "session_id": f"s-{len(seen)}"}
        monkeypatch.setattr(hook.sys, "stdin", io.StringIO(json.dumps(event)))
        hook.main(["--client", client])
        text = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
        seen.append(text)
        return text

    seen: list[str] = []
    before = shown(packet)
    held = []
    least = hook._client_size(before) + hook._HOOK_CONTEXT_EXTRAS_CHARS
    for spare in (0, 400, 1000, 1500, 4000):
        room = least + spare
        monkeypatch.setattr(hook, "HOOK_CONTEXT_MAX_CHARS", room)
        text = shown(packet | {"fitting_lines": {
            "about": fitting_lines.ABOUT, "state": "ready", "supersession": "checked", "items": lines, "omitted": 1}})
        assert hook._client_size(text) <= room
        assert set(before.splitlines()) <= set(text.splitlines()), room
        count = text.count("Lesson ")
        assert [f"Lesson {n}:" in text for n in range(6)] == [n < count for n in range(6)], "the last ranked line goes first"
        assert ("lines that may fit" in text) == bool(count)
        assert not count or f"{7 - count} more not shown" in text
        held.append(count)
    assert held == sorted(held) and held[0] == 0 and held[-1] == 6 and len(set(held)) > 3


def test_the_framing_of_the_block_stays_short() -> None:
    assert len(fitting_lines.ABOUT) <= 350


def test_the_stored_vectors_of_several_pages_are_read_by_text(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    paths = _library(vault, monkeypatch, {
        "one": "One.\n\n- [fact] Clay is heavy ^a\n", "two": "Two.\n\n- [fact] Glaze is thin ^b\n", "three": "Three.\n\n- [fact] Sand is dry ^c\n",
    }, {"Clay is heavy": 0.5})
    index = embeddings.get_embedding_index(vault)

    vectors, space = index.stored_unit_vectors([paths["one"], paths["two"], "Knowledge Base/Notes/absent.md"])

    assert set(vectors) == {"Clay is heavy", "Glaze is thin"}
    assert space is not None and space.fingerprint == FINGERPRINT
    np.testing.assert_array_equal(vectors["Clay is heavy"], _toward_turn(0.5))
    assert index.stored_unit_vectors([]) == ({}, None)


def test_vectors_of_another_encoder_score_no_line(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A product of vectors from two encoders is a number without a meaning."""
    paths = _library(vault, monkeypatch, {"one": "One.\n\n- [fact] Clay is heavy ^a\n"}, {"Clay is heavy": 0.5})
    message = working_set.MessageReading(text=TURN, meaning="ready", vector=_toward_turn(1.0), floor=lambda lines: 0.1)

    assert fitting_lines._scores(vault, message, set(paths.values()), {"Clay is heavy"}) == (
        {"Clay is heavy": pytest.approx(0.5)}, None)
    monkeypatch.setattr(embeddings, "activation_fingerprint", lambda: "another-encoder")
    assert fitting_lines._scores(vault, message, set(paths.values()), {"Clay is heavy"}) == ({}, "meaning_unread")
