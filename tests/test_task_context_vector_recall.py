"""Task discovery ranks with the dense reading search_memory uses, so wording that shares no term still finds a page.

The fixtures plant the vectors (an activation query lands where the test puts it, as a real encoder places a
paraphrase near its source); the vault, the catalogue, the resident recall matrix, the lexical index, egress
and the task-context lanes are real.
"""

from pathlib import Path
from types import SimpleNamespace

import pytest
from test_activate_context_maps import _activate
from test_activation_related_pages import _planted_vault, _random_unit, _toward_turn
from test_context_catalogue import _built, _write

from evermatter import embeddings, lexstore, readiness, working_set_index

BODY = "Bring the handheld gauge to the depot service desk for a calibration quote."
PARAPHRASE = "Where do I take the pressure meter to get it recalibrated?"


def _task(vault: Path, turn: str, **kwargs) -> tuple[dict, set[str]]:
    block = _activate(vault, turn=turn, max_chars=8000, **kwargs)["task_context"]
    return block, {item["source_ref"] for item in block["candidates"]}


@pytest.fixture
def planted(vault: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    # The turn slice drops a candidate it already carries; with it off, the task context shows discovery itself.
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    paths = _planted_vault(vault, monkeypatch, {"Gauge calibration": (BODY, _toward_turn(1.0))})
    _built(vault).close()
    return paths["Gauge calibration"]


def test_a_paraphrase_without_a_shared_term_finds_the_page_through_the_dense_reading(
    vault: Path, planted: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    _block, keyword_only = _task(vault, PARAPHRASE)
    assert planted not in keyword_only  # the keyword lane alone misses it

    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS")
    block, refs = _task(vault, PARAPHRASE)
    assert planted in refs
    assert block["state"] == "ready"


def test_a_stale_keyword_index_still_lets_the_dense_reading_find_the_page(
    vault: Path, planted: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Right after a cutover the keyword index lags; recall must return what the dense reading finds, marked partial."""
    stale = SimpleNamespace(value=None, readiness=SimpleNamespace(status="stale", complete=False))
    monkeypatch.setattr(lexstore, "search_bm25_result", lambda *args, **kwargs: stale)
    block, refs = _task(vault, PARAPHRASE)
    assert planted in refs
    assert block["state"] == "partial"
    assert {"role": "task_context", "reason": "lane_failed"} in block["missing"]


def test_an_unrelated_turn_gets_no_dense_candidates(vault: Path, planted: str, monkeypatch: pytest.MonkeyPatch) -> None:
    turn = "Thanks, that is everything for today."
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    keyword_block, keyword_only = _task(vault, turn)

    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS")
    # The turn's vector points nowhere near any stored chunk, so no chunk clears the chance band.
    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", lambda text: _random_unit("unrelated " + text))
    block, refs = _task(vault, turn)
    assert refs == keyword_only
    assert block["state"] == keyword_block["state"]


@pytest.mark.parametrize("retired", [False, True])
def test_only_a_current_named_workstation_note_gets_title_precedence(
    vault: Path, monkeypatch: pytest.MonkeyPatch, retired: bool,
) -> None:
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "on")
    successor = 'superseded_by: "[[Upgrade selection]]"\n' if retired else ""
    _write(vault, "Knowledge Base/Notes/Research/Maple workstation.md", (
        "---\ntype: research-note\nstatus: active\ntitle: Maple workstation (custom build)\n"
        f"{successor}"
        "tags: [cpu, gpu, maple-workstation]\n---\n\n# Maple workstation (custom build)\n\n"
        "- [decision] The desktop CPU and motherboard upgrade waits for the Helix 7 platform. ^cpu\n"
        "- [decision] Keep the current GPU until the motherboard and power supply are confirmed. ^gpu\n"
    ))
    if retired:
        _write(vault, "Knowledge Base/Notes/Research/Upgrade selection.md", (
            "---\ntype: research-note\nstatus: active\n---\n\n# Upgrade selection\n\n"
            "- [decision] Buy Helix 7 now for the Maple workstation plan. ^current\n"
            "The Maple workstation plan and the Raven microphone need no compatibility changes.\n"
        ))
    _write(vault, "Knowledge Base/Entities/Equipment/Raven microphone.md", (
        "---\ntype: entity\nentity_type: equipment\nstatus: active\n---\n\n# Raven microphone\n\n"
        "USB sound accessory used beside the Maple workstation for games. The microphone needs no CPU or GPU upgrade.\n"
    ))
    _write(vault, "Knowledge Base/Entities/Equipment/Harbour monitor.md", (
        "---\ntype: entity\nentity_type: equipment\nstatus: active\n---\n\n# Harbour monitor\n\n"
        "The display can be used with the desktop GPU. Its reviews compare Helix 7 and older desktop CPUs.\n"
    ))
    _write(vault, "Knowledge Base/Notes/Insights/Maple game settings.md", (
        "---\ntype: note\nstatus: active\n---\n\n# Maple game settings\n\n"
        "Desktop workstation GPU and CPU graphics presets for tonight. The Helix 7 test used this workstation.\n"
    ))
    _write(vault, "Knowledge Base/Notes/Insights/Simple cable wiring.md", (
        "---\ntype: note\nstatus: active\n---\n\n# Simple cable wiring\n\n"
        "Cable and peripherals beside a Maple workstation. Its GPU can drive two displays.\n"
    ))
    index = working_set_index.WorkingSetIndex(vault)
    try:
        index.rebuild()
    finally:
        index.close()
    _built(vault).close()
    lexstore.ensure_fresh(vault)

    packet = _activate(
        vault, turn="What is the Maple workstation plan for Helix 7 and is the Raven microphone compatible?",
        max_chars=4000,
    )

    assert packet["turn_slice"]["items"][0]["title"] == "Raven microphone"
    expected_lead = "Upgrade selection" if retired else "Maple workstation (custom build)"
    assert packet["task_context"]["candidates"][0]["title"] == expected_lead


def test_everyday_words_in_a_long_turn_do_not_name_a_notes_title(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The title check counted every word of the turn, so "how", "to" and "make" named an unrelated note and moved
    it ahead of the note that the turn asks about."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _write(vault, "Knowledge Base/Notes/Research/Spring evening talk.md", (
        "---\ntype: research-note\nstatus: active\ntitle: Spring evening talk\n---\n\n# Spring evening talk\n\n"
        "The guest lecturer spoke about principles, dreams and ambition. "
        "He said it is important to stand out by finishing what you start.\n"
    ))
    _write(vault, "Knowledge Base/Notes/Research/Morning routine.md", (
        "---\ntype: research-note\nstatus: active\ntitle: How to make the most of the morning routine\n---\n\n"
        "# How to make the most of the morning routine\n\n"
        "Wake early, stretch, and write down what is important before you read any messages.\n"
    ))
    index = working_set_index.WorkingSetIndex(vault)
    try:
        index.rebuild()
    finally:
        index.close()
    _built(vault).close()
    lexstore.ensure_fresh(vault)

    packet = _activate(vault, turn=(
        "At Brackenmoor there was a lecturer, I think it was Edrin but I'm not sure, who talked about principles, "
        "dreams, ambition and how important it is to make yourself stand out. What did he actually say?"
    ), max_chars=8000)

    titles = [item["title"] for item in packet["task_context"]["candidates"]]
    assert titles[:2] == ["Spring evening talk", "How to make the most of the morning routine"]


def test_a_title_that_the_turn_names_in_distinctive_words_still_leads(
    vault: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Counting only the keyword reading's kept words must still move a note that the turn names ahead of a note
    that only shares its words."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _write(vault, "Knowledge Base/Notes/Research/Hillside orchard pruning plan.md", (
        "---\ntype: research-note\nstatus: active\ntitle: Hillside orchard pruning plan\n---\n\n"
        "# Hillside orchard pruning plan\n\n"
        "Cut back the old apple trees in late winter, a third of each crown a year. "
        "Keep the cuttings for the compost bays.\n"
    ))
    _write(vault, "Knowledge Base/Notes/Research/Winter jobs list.md", (
        "---\ntype: research-note\nstatus: active\ntitle: Winter jobs list\n---\n\n# Winter jobs list\n\n"
        "Agreed this winter: pruning on the hillside orchard waits for dry weather. "
        "Remind the orchard team about pruning saws and the hillside ladder.\n"
    ))
    index = working_set_index.WorkingSetIndex(vault)
    try:
        index.rebuild()
    finally:
        index.close()
    _built(vault).close()
    lexstore.ensure_fresh(vault)

    packet = _activate(
        vault, turn="Remind me what we agreed for the hillside orchard pruning this winter.", max_chars=8000,
    )

    titles = [item["title"] for item in packet["task_context"]["candidates"]]
    assert titles[:2] == ["Hillside orchard pruning plan", "Winter jobs list"]


@pytest.mark.parametrize("apostrophe", ["'", "\u2019"])
def test_one_possessive_name_does_not_name_a_title(
    vault: Path, monkeypatch: pytest.MonkeyPatch, apostrophe: str,
) -> None:
    """"Marlow's" counted as two words of a title, so any note with the owner's name in its title moved ahead of the
    note that the turn asks about."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    _write(vault, "Knowledge Base/Notes/Research/Streaming history.md", (
        "---\ntype: research-note\nstatus: active\ntitle: Streaming history and next series\n---\n\n"
        "# Streaming history and next series\n\n"
        "Viewing history: Lantern Hour, watched with Robin. Marlow's opinion of Lantern Hour: slow start, strong end.\n"
    ))
    _write(vault, "Knowledge Base/Notes/Research/Harbour tolls.md", (
        "---\ntype: research-note\nstatus: active\ntitle: Marlow's position on harbour tolls\n---\n\n"
        "# Marlow's position on harbour tolls\n\nMarlow's view is that small boats should pay less than ferries.\n"
    ))
    index = working_set_index.WorkingSetIndex(vault)
    try:
        index.rebuild()
    finally:
        index.close()
    _built(vault).close()
    lexstore.ensure_fresh(vault)

    def titles(turn: str) -> list[str]:
        packet = _activate(vault, turn=turn.replace("'", apostrophe), max_chars=8000)
        return [item["title"] for item in packet["task_context"]["candidates"]]

    asked = "Recall Marlow's viewing history and opinion of Lantern Hour, including whether Robin watched."
    assert titles(asked)[:2] == ["Streaming history and next series", "Marlow's position on harbour tolls"]
    # Two words of the title still name it, the possessive among them.
    assert titles("What was Marlow's position, with the viewing history of Lantern Hour?")[0] == (
        "Marlow's position on harbour tolls"
    )


def test_a_cold_matrix_in_a_running_service_is_reported_and_reloaded_in_the_background(
    vault: Path, planted: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    index = embeddings.get_embedding_index(vault)
    index.unload_cache()  # evicted after an idle gap, long after warm-up finished
    monkeypatch.setattr(readiness, "runtime_managed", lambda: True)
    monkeypatch.setattr(readiness, "should_defer", lambda component: False)
    started: list[bool] = []
    original = type(index).require_resident_matrix

    def require(self):
        started.append(True)
        return original(self)

    monkeypatch.setattr(type(index), "require_resident_matrix", require)
    block, refs = _task(vault, "Bring the handheld gauge to the depot for a calibration quote")
    assert planted in refs  # the keyword lane still ranks it
    assert block["state"] == "partial"
    assert {"role": "task_context", "reason": "lane_failed"} in block["missing"]
    assert started  # the lane asked for the matrix, which starts the one background load


def test_a_page_both_readings_rank_leads_when_more_keyword_matches_than_leads_crowd_it(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A word the turn shares with a busier subject must not fill every lead before the dense reading counts.

    Thirteen pages repeat the turn's word in another sense, so the keyword reading ranks each of them above
    the page the turn is about, which names the word once. The dense reading places only that page at the turn.
    """
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    crowd = {
        f"Ledger export {n}": (f"Ledger ledger ledger export run {n}: the ledger totals and ledger columns.",
                               _random_unit(f"crowd {n}"))
        for n in range(13)
    }
    answer = (
        "Notes from the Thursday walkthrough with the reviewer. She explained how the opening balances were "
        "carried over, why two suppliers were merged, and what the ledger should show after the merge.",
        _toward_turn(0.95),
    )
    paths = _planted_vault(vault, monkeypatch, {**crowd, "Thursday walkthrough": answer})
    _built(vault).close()

    block, _refs = _task(vault, "what did the auditor say about the ledger?")

    assert len(block["candidates"]) > 1
    assert block["candidates"][0]["source_ref"] == paths["Thursday walkthrough"]


def test_the_agents_focus_reaches_discovery(vault: Path, planted: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    _block, refs = _task(
        vault, "ok, continue", conversation={"focus": "handheld gauge calibration quote at the depot service desk"},
    )
    assert planted in refs
