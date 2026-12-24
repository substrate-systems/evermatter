"""Recall serves a cited recording's passage on the compiled page that lists the recording in `sources`.

The vault holds English pages that share the turn's words, a compiled page that shares none of them, and a meeting
recording in another language that the page cites. The fixtures plant the vectors, as a real encoder places a
paraphrase near the moment it describes; the vault, the catalogue, the graph, the resident recall matrix, the
lexical index, egress and the final guard are real. The context catalogue keeps recordings out of the leads.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_activate_context_maps import _activate
from test_activation_related_pages import FINGERPRINT, _passages, _random_unit, _toward_turn
from test_activation_signature_evidence import _plant_background
from test_context_catalogue import _built, _write
from test_find_cited_recording import (
    MATCHED_LINE,
    RECORDING,
    RECORDING_TITLE,
    SEGMENT,
    TRANSCRIPT_LINES,
)
from test_governance_egress import _external
from test_method_fit_activation import _judge
from test_working_set_index import _seed_structure

from evermatter import (
    commands,
    context_fit,
    context_task,
    embeddings,
    find,
    lexstore,
    readiness,
    recall_space,
    recall_summary,
    served_context,
    source_corrections,
    working_set,
    working_set_runtime,
)

TURN = "What did the Quillmere growers say about keeping autumn rain for the dry summer?"
#: The compiled page that cites the recording. It shares no word with the turn, so only the dense reading finds it.
NOTE = "Knowledge Base/Notes/Insights/shed-meeting-tool-book.md"
SKILL = "Knowledge Base/Skills/shed-meeting/SKILL.md"
ENTITY = "Knowledge Base/Entities/Groups/Quillmere growers.md"
RECORDING_ID = "0b5a7c1e-3d2f-4c6a-9e18-7f4b2d6c8a90"
CITES = 'sources:\n  - "[[Evidence/Talks/audio/hill-growers-evening.wav]]"\n'


def _competitor(number: int) -> tuple[str, str]:
    return f"Knowledge Base/Notes/Insights/quillmere-rain-{number:02d}.md", (
        f"---\ntype: insight\nstatus: active\n---\n\n# Quillmere rain plan {number:02d}\n\n"
        "The Quillmere growers keep autumn rain for the dry summer in covered clay jars.\n"
    )


def _recording() -> str:
    return (
        f'---\ntype: source\nexomem_id: {RECORDING_ID}\ntitle: "{RECORDING_TITLE}"\nsource_type: unclassified\nmedia_type: audio\n'
        "evidence_file: Knowledge Base/Evidence/Talks/audio/hill-growers-evening.wav\n"
        "extracted_by: faster-whisper:large-v3+timed+diarized\nasr_language: pt\n"
        "speakers: [Speaker A, Speaker B, Speaker C]\n---\n\n"
        f"# {RECORDING_TITLE}\n\n## Extracted text\n\n" + "\n".join(TRANSCRIPT_LINES) + "\n"
    )


def _note(*, listed: bool = True) -> str:
    return (
        f"---\ntype: insight\nstatus: active\n{CITES if listed else ''}---\n\n# Shed meeting tool book and hose rota for each bed\n\n"
        "The shed meeting set up a shared tool book at the door and a hose rota for each bed.\n"
    )


def _vault(
    vault: Path, monkeypatch: pytest.MonkeyPatch, *, competitors: int, recording: float = 0.95,
    citing: dict[str, tuple[str, float]] | None = None,
) -> list[str]:
    """The vault, its indexes and the planted vectors; returns the competitor pages, best first.

    `competitors` English pages share the turn's words and score 0.6 to 0.73 on the dense reading. `citing` maps each
    further page to its text and score; by default the note cites the recording at 0.5. The recording's one row holds
    the transcript's rain-barrel moment and scores `recording`.
    """
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    ranked = [_write(vault, *_competitor(number)) for number in range(competitors)]
    pages = citing if citing is not None else {NOTE: (_note(), 0.5)}
    for rel, (text, _score) in pages.items():
        _write(vault, rel, text)
    _write(vault, RECORDING, _recording())
    _seed_structure(vault)
    background = _plant_background(vault)

    monkeypatch.delenv("EVERMATTER_DISABLE_EMBEDDINGS", raising=False)
    monkeypatch.setattr(embeddings, "embed_activation_passages", _passages)
    monkeypatch.setattr(embeddings, "embed_activation_passages_if_loaded", _passages)
    monkeypatch.setattr(embeddings, "activation_fingerprint", lambda: FINGERPRINT)
    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", lambda text: _toward_turn(1.0))
    monkeypatch.setattr(readiness, "should_defer", lambda component: False)
    monkeypatch.setattr(recall_space, "resident_fingerprint", lambda model: FINGERPRINT)
    recall = embeddings.get_embedding_index(vault)
    for page in background:
        rel = str(page.relative_to(vault))
        recall.upsert_file(rel, ["background chunk"], _random_unit(rel)[None, :], 1.0)
    # The best competitor comes first, as the lanes rank it.
    for place, rel in enumerate(ranked):
        recall.upsert_file(rel, ["competitor chunk"], _toward_turn(0.73 - 0.01 * place)[None, :], 1.0)
    for rel, (_text, score) in pages.items():
        recall.upsert_file(rel, ["citing chunk"], _toward_turn(score)[None, :], 1.0)
    recall.upsert_file(RECORDING, [f"{RECORDING_TITLE}\n\n{SEGMENT}"], _toward_turn(recording)[None, :], 1.0)
    recall.all_vectors()
    lexstore.ensure_fresh(vault)
    _built(vault).close()
    working_set_runtime.reset_caches_for_tests()
    return ranked


def _served(block: dict) -> dict[str, dict]:
    return {item["source_ref"]: item for item in (*block["candidates"], *block["methods"]["items"])}


def _carried(block: dict) -> list[dict]:
    return [item["recording_passage"] for item in _served(block).values() if "recording_passage" in item]


def _cited(block: dict) -> dict:
    return block.get("cited_recording") or {}


def test_a_page_past_the_lead_limit_is_brought_in_with_its_recordings_passage(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the moment that only a recording holds staying out of recall.

    Fourteen English pages outrank the note, so it fused past the twelve leads and recall served nothing of the
    recording. The recording's row ranks first, so its citing note takes the last place with the passage.
    """
    ranked = _vault(vault, monkeypatch, competitors=14)
    packet = _activate(vault, turn=TURN, max_chars=8000)
    block = packet["task_context"]
    served = _served(block)

    assert NOTE in served, f"the citing note is not a lead: {list(served)}"
    assert RECORDING not in served
    assert len(block["candidates"]) == context_task.MAX_CANDIDATES
    # A page without an id has its path as its ref; the twelfth competitor gave up its place.
    assert _cited(block) == {"outcome": "brought_in", "displaced": ranked[context_task.MAX_CANDIDATES - 1]}
    assert [item["source_ref"] for item in block["candidates"]] == [*ranked[: context_task.MAX_CANDIDATES - 1], NOTE]
    assert {"role": "task_context", "reason": "lane_truncated"} in block["missing"]

    passage = served[NOTE]["recording_passage"]
    lines = passage["text"].split("\n")
    assert lines[0] == MATCHED_LINE
    assert set(lines) <= set(TRANSCRIPT_LINES)
    assert passage["at"] == "8:05"
    assert passage["extracted_by"] == "faster-whisper:large-v3+timed+diarized"
    assert passage["asr_language"] == "pt"
    assert passage["reason"]
    opened = commands.op_read_memory(vault, path=RECORDING, offset=passage["offset"])
    assert opened["body"].startswith(passage["text"])

    # The compact reply carries the passage on its lead and the outcome in its diagnostics part.
    compact = recall_summary.project(packet, "compact")
    compact_leads = {item.get("ref"): item for item in compact["task_context"]["candidates"]}
    assert compact_leads[served[NOTE]["ref"]]["recording_passage"]["text"] == passage["text"]
    # The served context credits a later read.
    full = recall_summary.project(packet, "full")
    assert full["diagnostics"]["blocks"]["task_context"]["fields"]["cited_recording"]["outcome"] == "brought_in"
    recorded = served_context.metadata(packet)["task_context"]["candidates"]
    assert {"ref": passage["ref"], "source_ref": RECORDING, "source_version": passage["source_version"],
            "read_ref": RECORDING} in [item.get("recording_passage") for item in recorded]


def test_a_citing_lead_carries_the_passage_in_its_place(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a passage that moves or duplicates a lead that the turn already found."""
    _vault(vault, monkeypatch, competitors=3)
    block = _activate(vault, turn=TURN, max_chars=8000)["task_context"]
    # The same vault with the recording's row far from the turn: no recording qualifies, so discovery's order stands.
    recall = embeddings.get_embedding_index(vault)
    recall.upsert_file(RECORDING, [f"{RECORDING_TITLE}\n\n{SEGMENT}"], _random_unit(RECORDING)[None, :], 1.0)
    recall.all_vectors()
    working_set_runtime.reset_caches_for_tests()
    without = _activate(vault, turn=TURN, max_chars=8000)["task_context"]

    assert _cited(without) == {"outcome": "none_qualified"}
    assert _cited(block) == {"outcome": "attached"}
    assert [item["source_ref"] for item in block["candidates"]] == [item["source_ref"] for item in without["candidates"]]
    assert [passage["source_ref"] for passage in _carried(block)] == [RECORDING]
    assert "recording_passage" in _served(block)[NOTE]


def _leading_note() -> str:
    """The citing note with the turn's own words, so both lanes rank it among the first leads, as a class record is."""
    return _note() + "The Quillmere growers met in the shed about keeping autumn rain for the dry summer.\n"


def test_a_lead_carries_its_recordings_line_when_many_pages_outrank_that_line(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches the case a person meets: the note is a lead, and its recording's line ranks far down.

    A transcript in another language than the turn scores below every page written in the turn's language, so a
    gate on the line's rank never fires for the person's own recordings. The note lists the recording, so its line
    is tested against chance for that recording's rows alone, and it rides the note.
    """
    _vault(vault, monkeypatch, competitors=14, recording=0.55, citing={NOTE: (_leading_note(), 0.9)})
    block = _activate(vault, turn=TURN, max_chars=8000)["task_context"]
    served = _served(block)

    assert NOTE in [item["source_ref"] for item in block["candidates"]]
    assert _cited(block) == {"outcome": "attached"}
    passage = served[NOTE]["recording_passage"]
    assert passage["text"].split("\n")[0] == MATCHED_LINE
    assert passage["at"] == "8:05"
    assert RECORDING not in served


def test_a_lead_carries_no_line_of_its_recording_that_scores_at_chance(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a weak match riding its note: the note vouches for its recording, not for every turn."""
    _vault(vault, monkeypatch, competitors=14, recording=0.02, citing={NOTE: (_leading_note(), 0.9)})
    packet = _activate(vault, turn=TURN, max_chars=8000)
    block = packet["task_context"]

    assert NOTE in [item["source_ref"] for item in block["candidates"]]
    assert _cited(block) == {"outcome": "none_qualified"}
    assert _carried(block) == []
    assert "barris" not in json.dumps(packet, ensure_ascii=False)


@pytest.mark.parametrize(
    ("recording", "listed", "hidden", "outcome"),
    [
        # Fourteen admitted pages score above the recording's row, more than the lead limit.
        (0.55, True, False, "none_qualified"),
        # The store's access policy withholds the recording, so it takes no rank.
        (0.95, True, True, "none_qualified"),
        # The note names the recording only in its body.
        (0.95, False, False, "not_cited"),
    ],
    ids=["past-the-lead-limit", "may-not-read", "not-cited"],
)
def test_a_recording_that_does_not_qualify_serves_nothing_and_says_why(
    vault: Path, monkeypatch: pytest.MonkeyPatch, recording: float, listed: bool, hidden: bool, outcome: str,
) -> None:
    """Catches a gate looser than search's: a recording the reply must not carry, or one the caller may not read."""
    note = _note(listed=listed) if listed else _note(listed=False) + "\nRecorded at [[Evidence/Talks/audio/hill-growers-evening.wav]].\n"
    _vault(vault, monkeypatch, competitors=14, recording=recording, citing={NOTE: (note, 0.5)})
    if hidden:
        indexable = working_set._store_indexable
        monkeypatch.setattr(
            working_set, "_store_indexable",
            lambda root: lambda path: path != RECORDING and ((indexable(root) or (lambda _path: True))(path)),
        )
    packet = _activate(vault, turn=TURN, max_chars=8000)
    block = packet["task_context"]

    assert _cited(block) == {"outcome": outcome}
    assert _carried(block) == []
    assert NOTE not in _served(block)
    assert "barris" not in json.dumps(packet, ensure_ascii=False)


def test_a_note_that_lists_its_recording_as_evidence_carries_the_passage(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a source field fixed in code: the registry binds more than one field to a relation that sources."""
    note = _note().replace("sources:", "evidence:", 1)
    assert "evidence:" in note
    _vault(vault, monkeypatch, competitors=14, citing={NOTE: (note, 0.5)})
    block = _activate(vault, turn=TURN, max_chars=8000)["task_context"]

    assert _cited(block)["outcome"] == "brought_in"
    assert [passage["source_ref"] for passage in _carried(block)] == [RECORDING]


@pytest.mark.parametrize(
    ("link", "competitors"),
    [
        ("Evidence/Talks/audio/hill-growers-evening.wav", 3),
        ("hill-growers-evening.wav", 3),
        # Fourteen pages outrank the note, so its recording's row alone would bring it in past the leads.
        ("Evidence/Talks/audio/hill-growers-evening.wav", 14),
    ],
    ids=["by-a-lead", "by-a-leads-short-link", "past-the-leads"],
)
def test_a_replaced_recording_supplies_no_passage(
    vault: Path, monkeypatch: pytest.MonkeyPatch, link: str, competitors: int
) -> None:
    """Catches a note's link that brings back the words of a recording page that a successor replaced."""
    note = _note().replace("Evidence/Talks/audio/hill-growers-evening.wav", link)
    ranked = _vault(vault, monkeypatch, competitors=competitors, citing={NOTE: (note, 0.5)})
    find.shared_resolver(vault)
    assert _carried(_activate(vault, turn=TURN, max_chars=8000)["task_context"]), "control: the link carries the passage"

    receipts = source_corrections.receipt_root(vault)
    receipts.mkdir(parents=True, exist_ok=True)
    (receipts / f"{RECORDING_ID}.json").write_bytes(b"")  # The file name alone silences the page.
    working_set_runtime.reset_caches_for_tests()
    packet = _activate(vault, turn=TURN, max_chars=8000)
    assert not _carried(packet["task_context"]) and MATCHED_LINE not in json.dumps(packet, default=str, ensure_ascii=False)
    # A silent recording takes no lead's place either.
    assert "displaced" not in _cited(packet["task_context"])
    leads = [item["source_ref"] for item in packet["task_context"]["candidates"] if item["source_ref"] in ranked]
    assert leads == ranked[: context_task.MAX_CANDIDATES]


def test_a_restricted_caller_gets_its_leads_and_no_passage(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches a passage on a restricted caller's reply, which egress refuses whole, as it refuses task links."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_RELEASED_CORPUS_TASKS", "on")
    _vault(vault, monkeypatch, competitors=3)
    block = _activate(vault, caller=_external(), turn=TURN, max_chars=8000)["task_context"]

    assert block["candidates"]
    assert "cited_recording" not in block
    assert _carried(block) == []


def test_a_citing_page_that_only_the_turn_slice_serves_carries_no_passage(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a reply that reports a passage that no served item carries."""
    entity = (
        f"---\ntype: entity\nentity_type: organisation\nstatus: active\ncreated: 2026-01-01\nupdated: 2026-01-01\n"
        f"{CITES}---\n\n# Quillmere growers\n\n## Summary\n\nA growers' group that meets in the hill shed.\n"
    )
    _vault(vault, monkeypatch, competitors=3, citing={ENTITY: (entity, 0.5)})
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "on")
    packet = _activate(vault, turn=TURN, max_chars=8000)
    block = packet["task_context"]

    assert ENTITY in json.dumps(packet.get("turn_slice") or {}), "the turn slice does not serve the entity"
    assert _cited(block) == {"outcome": "left_out"}
    assert _carried(block) == []


def test_a_selected_method_carries_the_passage_of_the_recording_its_page_cites(
    vault: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Catches the passage lost when the method-fit judgment serves the citing page as a method, not a lead."""
    config = tmp_path / "method-fit.json"
    config.write_text(json.dumps({
        "placement": "local", "runtime": "ollama", "endpoint": "http://127.0.0.1:11434", "model": "planted",
        "model_revision": "r1", "runtime_version": "v1", "timeout_seconds": 5, "max_input_chars": 32000,
        "max_output_tokens": 256, "resource_allowance_gib": 1,
    }), encoding="utf-8")
    monkeypatch.setenv(context_fit.METHOD_FIT_ENV, str(config))
    skill = (
        f"---\nname: shed-meeting\ndescription: Run the shed meeting and keep its tool book.\ntype: research-note\n"
        f"status: active\n{CITES}---\n\n# Shed meeting\n\n1. Read the tool book at the door.\n2. Agree the hose rota.\n"
    )
    _vault(vault, monkeypatch, competitors=3, citing={SKILL: (skill, 0.5)})
    _judge(monkeypatch, {"methods": ["shed-meeting"]})
    block = _activate(vault, turn=TURN, max_chars=8000)["task_context"]

    (method,) = [item for item in block["methods"]["items"] if item["source_ref"] == SKILL]
    assert method.get("selection") == context_task.METHOD_FIT
    assert _cited(block) == {"outcome": "attached"}
    assert method["recording_passage"]["text"].split("\n")[0] == MATCHED_LINE
    assert SKILL not in [item["source_ref"] for item in block["candidates"]]


def _with_allowance(monkeypatch: pytest.MonkeyPatch, allowance: int) -> None:
    """Give the task context exactly `allowance` characters, whatever the rest of the reply takes."""
    compile_context = context_task.compile_context
    monkeypatch.setattr(
        context_task, "compile_context", lambda root, **call: compile_context(root, **{**call, "max_chars": allowance}),
    )


def _bare(item: dict) -> dict:
    """A lead as the leads loop first seats it: without the passage and without its links."""
    return {key: value for key, value in item.items() if key not in ("recording_passage", "links")}


def test_the_matched_line_names_each_lead_it_pushes_out(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Catches leads that the passage pushed out of the reply with only a bare `budget` to show for it."""
    _vault(vault, monkeypatch, competitors=3)
    ample = _activate(vault, turn=TURN, max_chars=8000)["task_context"]
    leads = [_bare(item) for item in ample["candidates"]]
    note = next(item for item in leads if item["source_ref"] == NOTE)
    note["recording_passage"] = {**_served(ample)[NOTE]["recording_passage"], "text": MATCHED_LINE}
    # The note's title makes its line longer than the matched line, so the seat keeps that line whole.
    assert len(context_task.item_line(_bare(note))) > len(MATCHED_LINE)
    last = [item["source_ref"] for item in leads if item is not note][-1]
    # Room for every lead and the matched line, less one character: the last lead no longer fits, though it would
    # without the passage.
    _with_allowance(monkeypatch, context_task.packet_chars({"candidates": leads}) - 1)
    block = _activate(vault, turn=TURN, max_chars=8000)["task_context"]

    assert _served(block)[NOTE]["recording_passage"]["text"].startswith(MATCHED_LINE)
    assert _cited(block) == {"outcome": "attached", "evicted": [last]}
    assert [item["source_ref"] for item in block["candidates"]] == [
        item["source_ref"] for item in leads if item["source_ref"] != last
    ]
    assert {"role": "task_context", "reason": "budget"} in block["missing"]


def test_a_reply_too_small_for_the_matched_line_leaves_the_passage_out(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a passage that overruns the reply's room, or an outcome that claims a passage the reply lacks."""
    _vault(vault, monkeypatch, competitors=3)
    ample = _activate(vault, turn=TURN, max_chars=8000)["task_context"]
    note = _bare(_served(ample)[NOTE])
    _with_allowance(monkeypatch, context_task.packet_chars({"candidates": [note]}))
    block = _activate(vault, turn=TURN, max_chars=8000)["task_context"]

    assert _cited(block) == {"outcome": "left_out"}
    assert _carried(block) == []
    assert {"role": "task_context", "reason": "budget"} in block["missing"]


def test_a_recording_that_changes_before_the_final_guard_withholds_the_block(
    vault: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Catches a passage served from a transcript that changed after recall cut it."""
    _vault(vault, monkeypatch, competitors=3)
    guard = context_task.guarded

    def recording_changes_first(root, caller, block, **kwargs):
        (root / RECORDING).write_text((root / RECORDING).read_text() + "[12:30] [Speaker C]: Uma nota tardia.\n")
        return guard(root, caller, block, **kwargs)

    monkeypatch.setattr(context_task, "guarded", recording_changes_first)
    block = _activate(vault, turn=TURN, max_chars=8000)["task_context"]

    assert block["candidates"] == [] and block["methods"]["items"] == []
    assert {"role": "task_context", "reason": "lane_failed"} in block["missing"]
