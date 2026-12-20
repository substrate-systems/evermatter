"""Query-centred excerpts: a hit or lead shows the part of the page that answers, not its opening.

The checks below name what only the real selection catches: an excerpt anchored on the first mention
of a repeated word instead of the line that answers the query, a chunk excerpt opening on the chunk's
first line rather than the matching one, a task lead served without the passage that answers the turn,
a lead dropped for budget when only its excerpt had to go, and an excerpt served for a page whose
release changed its text. All content is invented.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_context_catalogue import INSIGHTS, _built, _page, _write
from test_context_task_context import PROCEDURE_ID, _approve_procedure
from test_governance_egress import _external
from test_working_set_withheld_twins import _withhold

from evermatter import (
    context_task,
    find_corpus,
    find_results,
    lexstore,
    recall_summary,
    served_context,
)
from evermatter import find as find_module

GEAR_BODY = (
    "Notes on the coffee gear and what happened to each piece.\n\n"
    "## Coffee\n\n"
    "The espresso machine was descaled in spring. The espresso machine needed descaling again in summer,\n"
    "and the espresso machine was descaled a third time after the holidays. Descaling the espresso machine\n"
    "is a quarterly chore now, and the espresso machine runs better for it.\n\n"
    "## Sale\n\n"
    "Sold the old espresso machine to a neighbour; the buyer paid 200 euros.\n"
)

TURN = "What did the lantern workshop decide about the beacon rotation?"
ANSWER = "The beacon rotation workshop decided to keep the winter schedule unchanged.\n"
FILLER = (
    "The lantern workshop keeps its tools in the cedar chest by the door. Oil for the hinges sits on the\n"
    "second shelf. Every spring the members sweep the floor, mend the chairs and oil the hinges again, and\n"
    "every autumn they check the glazing before the storms arrive. The ledger of small repairs goes back\n"
    "many years, and most entries concern the roof, the door and the windows rather than anything else.\n\n"
)


def _discover_packet(
    vault: Path, monkeypatch: pytest.MonkeyPatch, *, max_chars: int = 8000, turn: str = TURN
) -> dict:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    return _activate(vault, turn=turn, max_chars=max_chars)


def _lead(task: dict, path: str) -> dict:
    return next(item for item in task["candidates"] if item["source_ref"] == path)


def test_a_keyword_hit_shows_the_section_that_answers_not_the_first_mention(vault: Path) -> None:
    """Catches the excerpt anchoring on the first of several mentions instead of the line with the rare answer word."""
    target = _page(vault, "coffee-gear", body=GEAR_BODY)
    hits = find_module.find(vault, query="espresso machine buyer", mode="keyword", graph=False)
    hit = next(h for h in hits if h.path.endswith(target))
    for excerpt in (hit.excerpt, hit.as_dict()["excerpt"], hit.as_compact_dict()["excerpt"]):
        assert "buyer" in excerpt
        assert "descaled" not in excerpt


def test_a_dense_chunk_excerpt_shows_its_matching_line_not_the_chunk_opening(vault: Path) -> None:
    """Catches the chunk excerpt opening on the chunk's first 220 characters rather than the matching line."""
    filler = "The harbour ledger records mooring fees and rope. " * 8
    matching = "The lighthouse keeper trims the wick before dusk.\n"
    rel = _write(
        vault,
        f"{INSIGHTS}/harbour-ledger.md",
        f"---\ntype: insight\nstatus: active\n---\n\n# harbour-ledger\n\n{filler}\n\n{matching}",
    )
    path = vault / rel
    page = find_corpus.parse_page(path, path.stat().st_mtime, vault)
    assert page is not None
    chunk = f"{filler}\n\n{matching}"
    assert len(filler) > find_results.EXCERPT_MAX_LEN

    excerpt = find_results.semantic_excerpt(page, "lighthouse keeper wick", chunk, None)

    assert "trims the wick before dusk" in excerpt


def _lead_page(vault: Path) -> str:
    return _page(vault, "lantern-workshop", body=FILLER + ANSWER)


def test_a_task_lead_carries_the_line_that_answers_the_turn(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a task lead served as only title and ref, without the passage of the page that answers the turn."""
    lead = _lead_page(vault)
    packet = _discover_packet(vault, monkeypatch)
    item = _lead(packet["task_context"], lead)
    assert "keep the winter schedule unchanged" in item["excerpt"]
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"]
    projected = recall_summary.project(packet)
    candidate = next(
        entry for entry in projected["task_context"]["candidates"] if entry.get("excerpt")
    )
    assert "keep the winter schedule unchanged" in candidate["excerpt"]
    recorded = served_context.metadata(packet)["task_context"]["candidates"]
    assert next(entry for entry in recorded if entry.get("excerpt") is True)


def test_a_lead_that_does_not_fit_with_its_excerpt_is_served_without_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a lead dropped for budget when only its excerpt had to be left out for it to fit."""
    lead = _lead_page(vault)
    first = _discover_packet(vault, monkeypatch)
    item = _lead(first["task_context"], lead)
    excerpt = item["excerpt"]
    contribution = len(f" Excerpt: {json.dumps(str(excerpt), ensure_ascii=False)}")
    # The packet without the excerpt is `contribution` characters smaller, so a cap just above that
    # smaller size admits the lead only once the excerpt is dropped.
    # The task allowance is a fixed share of the cap, so the caps that admit the lead only without its
    # excerpt form a window twice the excerpt's width, ending near twice the block's size. Scan down from
    # above it in steps narrower than the window until the lead is served bare, rather than guess a cap.
    block_chars = context_task.packet_chars(first["task_context"])
    served = None
    packet = None
    step = max(30, contribution)
    for probe in range(12):
        cap = 2 * block_chars + 500 - probe * step
        if cap < 200:
            break
        packet = _activate(vault, turn=TURN, max_chars=cap)
        items = [
            entry for entry in packet["task_context"]["candidates"] if entry["source_ref"] == lead
        ]
        if items and "excerpt" not in items[0]:
            served = items[0]
            break
    assert served is not None, "no cap admitted the lead without its excerpt"
    assert packet["budget"]["used_chars"] <= packet["budget"]["limit_chars"]


def test_a_lead_under_a_release_strip_carries_no_excerpt(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches an excerpt served for a page whose release changed its text for this caller."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    carrier = "<!-- exomem-origin:abc123\nmanaged attribution line\n-->\n\n"
    lead = _page(vault, "lantern-workshop", body=FILLER + carrier + ANSWER)
    hidden = _page(vault, "hidden-reference", body="Withheld reference.\n")
    _withhold(vault, hidden, ceiling=0)
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _built(vault).close()
    lexstore.ensure_fresh(vault)
    packet = _activate(vault, _external(), turn=TURN, max_chars=8000)
    candidates = packet["task_context"]["candidates"]
    served = [item for item in candidates if item["source_ref"] == lead]
    assert served, "the release still serves the lead; only its excerpt is withheld"
    assert "excerpt" not in served[0]
    assert "winter schedule" not in str(
        [item.get("excerpt") for item in candidates if item.get("excerpt")]
    )


def test_a_window_cannot_quote_part_of_an_unresolved_reference(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The closing brackets fall outside any excerpt that also contains the matched line.
    link = "[[Unresolved detail|" + "alias " * 60 + "]]"
    lead = _page(vault, "lantern-workshop", body=FILLER + ANSWER + link)
    item = _lead(_discover_packet(vault, monkeypatch)["task_context"], lead)
    assert "winter schedule" in item["excerpt"]
    assert "Unresolved" not in item["excerpt"]


def test_a_question_shaped_query_is_carried_by_its_content_words() -> None:
    """Catches function words of a question outranking the line that names its subject."""
    opening = (
        "What did we decide about the lantern?\n"
        "What did we decide about the harbour?\n"
        "What did we decide about the roster?\n"
    ) * 3
    body = opening + "\nThe boat sale closed at the harbour office on Tuesday.\n"

    excerpt = find_results.query_excerpt(body, "What did we decide about the boat sale?")

    assert excerpt is not None and "boat sale closed" in excerpt


def test_a_stem_places_only_a_word_that_stems_back_to_it() -> None:
    """Catches a shared stem-shaped prefix placing the window on an unrelated word."""
    body = (
        "general notes about the workshop ledger. " * 30
    ) + "\nThe generator room inspection passed on Tuesday.\n"

    excerpt = find_results.query_excerpt(body, "generator inspection")

    assert excerpt is not None and "generator room inspection passed" in excerpt


def test_a_long_page_does_not_spend_its_place_cap_on_in_word_hits() -> None:
    """Catches `ai` inside said/email/detail exhausting the scan before the real AI sentence."""
    noise = "said email detail " * 3000
    body = noise + "The AI rollout pilot starts in the north workshop on Friday.\n"
    assert len(body) > 50_000

    excerpt = find_results.query_excerpt(body, "ai rollout")

    assert excerpt is not None and "AI rollout pilot starts" in excerpt


def test_an_answer_mid_line_opens_near_the_answer_not_at_the_paragraph_start() -> None:
    """Catches a one-line page opening at its first byte instead of the window that holds the answer."""
    opening = "The workshop ledger opens with ordinary inventory notes and shelf records. " * 4
    answer = "The beacon rotation decision keeps the winter schedule "
    detail = "with blue lens markers and a Tuesday handover for the night crew. "
    body = opening + answer + detail + "Ordinary closing notes. " * 5

    excerpt = find_results.query_excerpt(body, "beacon rotation blue lens markers")

    assert excerpt is not None
    assert "blue lens markers" in excerpt
    assert not excerpt.startswith("The workshop ledger opens")


def test_equal_weight_windows_choose_the_tighter_covering_span() -> None:
    """Catches the earliest window winning a tie only because it came first, not because it was tighter."""
    loose = "alpha " + ("ordinary filler words " * 7) + "beta"
    tight = "alpha beta beside the quay marker"
    body = f"{loose}\n\n{'a line of unrelated text ' * 8}\n\n{tight}\n"

    excerpt = find_results.query_excerpt(body, "alpha beta")

    assert excerpt is not None and "alpha beta beside the quay marker" in excerpt


def test_an_excerpt_never_displaces_a_lead_link_or_method(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches excerpt attachment changing which leads, links or methods the allowance admits."""
    target = _page(vault, "minutes", body="The committee published the record.")
    _page(vault, "lantern-workshop", body=FILLER + ANSWER + f"\n[[{target.removesuffix('.md')}]]\n")
    method = _page(
        vault, "rotation-check", f"exomem_id: {PROCEDURE_ID}\n",
        body="- [technique] Check the lantern workshop beacon rotation before each shift ^rotation\n",
    )
    _discover_packet(vault, monkeypatch)
    _approve_procedure(vault, method)
    normal = _activate(vault, turn=TURN, max_chars=3200)["task_context"]
    assert any(item.get("links") for item in normal["candidates"])
    assert any(item["source_ref"] == method for item in normal["methods"]["items"])
    assert any(item.get("excerpt") for item in normal["candidates"])
    without = _activate(vault, turn=TURN, max_chars=3200, initiator="product_hook")["task_context"]
    assert all("excerpt" not in item for item in without["candidates"])

    def shape(block: dict) -> tuple:
        return (
            [item["source_ref"] for item in block["candidates"]],
            [
                (item["source_ref"], item.get("links"), item.get("links_omitted"))
                for item in block["candidates"]
            ],
            block["methods"]["items"],
        )

    assert shape(normal) == shape(without)


def test_a_quoted_match_keeps_the_qualified_phrase(vault: Path) -> None:
    target = _page(vault, "harbour", body="Rotation beacon. " + FILLER + 'A "beacon rotation" starts Friday.')
    hits = find_module.find(vault, query='"beacon rotation"', mode="keyword", graph=False)
    hit = next(h for h in hits if h.path.endswith(target))
    assert "starts Friday" in hit.as_compact_dict()["excerpt"]


def test_a_greek_query_places_the_excerpt_at_the_final_sigma_match(vault: Path) -> None:
    target = _page(vault, "route", body="Η διαδρομή αλλάζει.\n" + FILLER + "\nφως διαδρομή στο λιμάνι.")
    hits = find_module.find(vault, query="φως διαδρομή", mode="keyword", graph=False)
    hit = next(h for h in hits if h.path.endswith(target))
    assert "φως διαδρομή" in hit.as_compact_dict()["excerpt"]


def test_a_long_turn_cannot_crowd_the_refresh_focus_out_of_its_lead(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = "orchard seedlings apple pear graft branch fruit pruning leaves sapling roots mulch tree harvest garden soil compost"
    lead = _page(vault, "minutes", body=f"{turn}\n{FILLER}\nThe harbour rotation starts Friday.")
    _discover_packet(vault, monkeypatch, turn=turn)
    packet = _activate(
        vault, turn=turn, trigger="task_refresh", conversation={"focus": "harbour rotation"}, max_chars=8000
    )
    item = _lead(packet["task_context"], lead)
    assert "focus" in item["origins"]
    assert "harbour rotation starts Friday" in item["excerpt"]


def test_opposite_normalization_shifts_do_not_hide_the_matching_line(vault: Path) -> None:
    # Each decomposed accent shortens under NFKC, and each later ligature grows by the same amount.
    body = "e\u0301 " * 300 + "beacon rotation" + " ﬁ" * 300
    target = _page(vault, "signals", body=body)
    hits = find_module.find(vault, query="beacon rotation", mode="keyword", graph=False)
    hit = next(h for h in hits if h.path.endswith(target))
    assert "beacon rotation" in hit.as_compact_dict()["excerpt"]
