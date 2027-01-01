"""A long message is read by meaning in a fixed number of pieces, its end first.

One reading takes about 40 tokens. A recall once read only the first 40 of a message, so a question below a pasted log
had no reading at all. The encoder here is planted (a text lands where the test puts it); the vault, the catalogue, the
resident matrix, the lexical index and the recall are real.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from test_activate_context_maps import _activate
from test_activation_related_pages import AXIS, OFF_AXIS, _planted_vault, _toward_turn
from test_context_catalogue import _built
from test_retrieve_nudge_conversation import hook
from test_working_set_resolve import _facts

from evermatter import (
    bm25,
    embeddings,
    lexstore,
    read_door_recall,
    runtime_resources,
    turn_pieces,
    working_set_conversation,
    working_set_resolve,
    working_set_runtime,
)

QUESTION = "Where do I take the pressure meter to get it recalibrated?"
STORY = (
    "The boiler room was cold again this morning and the caretaker had left the hatch open. "
    "Two of the valves were stiff, so the crew oiled them before lunch. "
    "After that the whole team carried the old pipes outside and stacked them by the fence. "
    "Nobody had written down which pipe came from which floor, so the sorting took an hour. "
    "The van came late and the driver wanted a signature from somebody in the office. "
)
LOG = "\n".join(
    f'  File "relay/worker_{n}.py", line {n}1, in dispatch\n    raise QueueTimeout("relay {n} gave no answer")'
    for n in range(1, 5)
)
JAPANESE = (
    "今朝も機械室はとても寒くて、管理人が扉を開けたままにしていました。"
    "弁が二つ固くなっていたので、昼食の前に油を差しました。"
    "そのあと全員で古い管を外に運び出して、塀のそばに積み上げました。"
    "どの管がどの階のものか誰も書いていなかったので、仕分けに時間がかかりました。"
    "圧力計の校正はどこに頼めばいいですか？"
)


def _squashed(text: str) -> str:
    return "".join(text.split())


@pytest.mark.parametrize(
    ("message", "first_read"),
    [
        (f"{LOG}\n\n{QUESTION}", QUESTION),
        (f"{STORY}{QUESTION}", QUESTION),
        (f"Who owns the relay queue now?\n{LOG}\n{QUESTION}", QUESTION),
        (JAPANESE, "圧力計の校正はどこに頼めばいいですか？"),
    ],
    ids=["log-first", "story-first", "two-questions", "japanese"],
)
def test_the_question_at_the_end_is_read_first_and_whole(message: str, first_read: str) -> None:
    pieces = turn_pieces.split(message).texts
    assert pieces[0].endswith(first_read)
    assert 1 < len(pieces) <= turn_pieces.MAX_PIECES


def test_a_question_below_a_log_is_read_without_the_lines_above_it() -> None:
    assert turn_pieces.split(f"{LOG}\n\n{QUESTION}").texts[0] == QUESTION


def test_a_question_at_the_start_is_in_the_second_reading() -> None:
    assert turn_pieces.split(f"{QUESTION}\n{LOG}\n{LOG}").texts[1].startswith(QUESTION)


def test_a_question_in_the_middle_is_read_when_the_pieces_cover_the_message() -> None:
    first, *later = STORY.split(". ")
    message = f"{first}. {QUESTION} {'. '.join(later)}"
    pieces = turn_pieces.split(message)
    assert pieces.whole
    assert any(QUESTION in text for text in pieces.texts)


@pytest.mark.parametrize("message", [STORY, "\n".join(LOG.splitlines()[:4]), JAPANESE.partition("。")[2]],
                         ids=["no-question", "log-alone", "japanese"])
def test_a_covered_message_loses_no_word_and_repeats_none(message: str) -> None:
    last, *others = turn_pieces.split(message).texts
    assert turn_pieces.split(message).whole
    first, *back = others
    assert _squashed("".join([first, *reversed(back), last])) == _squashed(message)


@pytest.mark.parametrize("message", ["", "   ", "ok", QUESTION, f"  {QUESTION}\n", "圧力計の校正はどこに頼めばいいですか？"])
def test_a_short_message_is_one_piece_as_it_is_written(message: str) -> None:
    assert turn_pieces.split(message) == ((message,), True)
    assert turn_pieces.of_message(message, "the pressure meter") == ((message,), True)


@pytest.mark.parametrize("filler", [STORY * 4000, "x" * 900_000, "\n" * 900_000 + STORY * 9, "9" * 400_000], ids=[
    "book", "one-run", "blank-lines", "digits",
])
def test_a_huge_message_makes_no_more_readings_and_says_it_is_not_whole(filler: str) -> None:
    pieces = turn_pieces.split(f"{filler}\n{QUESTION}")
    assert not pieces.whole
    assert pieces.texts[0] == QUESTION
    assert len(pieces.texts) <= turn_pieces.MAX_PIECES
    assert all(len(text) <= turn_pieces.PIECE_TOKENS * 41 for text in pieces.texts)


def test_a_focus_counts_as_one_of_the_readings() -> None:
    message = f"{STORY * 4}{QUESTION}"
    assert len(turn_pieces.of_message(message).texts) == turn_pieces.MAX_PIECES
    assert len(turn_pieces.of_message(message, "pressure meter").texts) == turn_pieces.MAX_PIECES - 1


# What a recall does with the pieces.


@pytest.fixture
def planted(vault: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A page near the question and many pages much nearer to the log. Neither shares a word with the message."""
    monkeypatch.setenv("EVERMATTER_ACTIVATION_PACKET", "maps")
    monkeypatch.setenv("EVERMATTER_ACTIVATION_TURN_SLICE", "off")
    near_log = (0.99 * OFF_AXIS + np.sqrt(1 - 0.99**2) * np.eye(len(AXIS), dtype=np.float32)[2]).astype(np.float32)
    pages = {f"Broker stall {n}": ("Consumers idle until the lease ends.", near_log) for n in range(40)}
    pages["Gauge calibration"] = ("Bring the handheld gauge to the depot service desk for a quote.", _toward_turn(0.8))
    paths = _planted_vault(vault, monkeypatch, pages)
    read: list[str] = []

    def encode(text: str) -> np.ndarray:
        read.append(text)
        return AXIS if "pressure meter" in text else OFF_AXIS

    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", encode)
    _built(vault).close()
    return SimpleNamespace(vault=vault, wanted=paths["Gauge calibration"], read=read)


def _found(packet: dict) -> list[str]:
    return [item["source_ref"] for item in packet["task_context"]["candidates"]]


def _partly_read(packet: dict) -> bool:
    return any("matched by its words only" in sentence for sentence in packet.get("limits", ()))


def test_a_log_above_the_question_does_not_take_its_place(planted: SimpleNamespace) -> None:
    packet = _activate(planted.vault, turn=f"{LOG}\n\n{QUESTION}", max_chars=8000)
    found = _found(packet)
    assert planted.wanted in found, found
    assert any("Broker stall" in path for path in found), "the log keeps its own share"
    assert not _partly_read(packet)


def test_each_piece_is_encoded_once_and_never_more_than_the_bound(planted: SimpleNamespace) -> None:
    packet = _activate(
        planted.vault, turn=f"{STORY * 6}\n{QUESTION}", conversation={"focus": "recalibrating the meter"}, max_chars=8000,
    )
    assert len(planted.read) == len(set(planted.read)) <= turn_pieces.MAX_PIECES, planted.read
    assert "recalibrating the meter" in planted.read
    assert planted.wanted in _found(packet)
    assert _partly_read(packet), packet.get("limits")


def test_a_short_message_is_read_as_before(planted: SimpleNamespace) -> None:
    packet = _activate(planted.vault, turn=QUESTION, max_chars=8000)
    assert planted.read == [QUESTION], "read once, whole"
    assert planted.wanted in _found(packet)
    assert not _partly_read(packet)


def test_a_reading_that_stops_midway_keeps_what_it_read_and_says_so(
    planted: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def encode(text: str) -> np.ndarray:
        if "pressure meter" not in text:
            raise runtime_resources.ModelBusyError("interactive")
        return AXIS

    monkeypatch.setattr(embeddings, "embed_activation_query_if_loaded", encode)
    packet = _activate(planted.vault, turn=f"{LOG}\n\n{QUESTION}", max_chars=8000)
    assert planted.wanted in _found(packet)
    assert _partly_read(packet), packet.get("limits")


def test_a_server_that_reads_nothing_by_meaning_says_nothing_about_the_message(
    planted: SimpleNamespace, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    assert not _partly_read(_activate(planted.vault, turn=f"{STORY * 6}\n{QUESTION}", max_chars=8000))


def test_a_later_stage_gets_every_reading_most_telling_first() -> None:
    message = f"{LOG}\n\n{QUESTION}"
    pieces = turn_pieces.split(message).texts
    vectors = [np.full(3, number, dtype=np.float32) for number in range(len(pieces))]
    with working_set_runtime.turn_vector_scope():
        assert working_set_runtime.remembered_turn_readings(message) == ()
        working_set_runtime.remember_turn_readings(message, pieces, vectors)
        working_set_runtime.remember_turn_vector("the meter", AXIS)
        working_set_runtime.remember_turn_vector("short", OFF_AXIS)
        readings = working_set_runtime.remembered_turn_readings(message, "the meter")
        assert [id(reading) for reading in readings] == [id(v) for v in (vectors[0], AXIS, *vectors[1:])]
        assert working_set_runtime.remembered_turn_vector(message) is vectors[0]
        assert working_set_runtime.remembered_turn_readings("short") == (OFF_AXIS,)


# The words of a long message.


def _asked_for(message: str, common: str, turn: str) -> set[str]:
    """The words of `message` that the search asks for. Those of `common` stand on many pages, all others on one."""
    def units(text: str) -> list:
        return list(bm25.token_units(working_set_runtime.content_words(text), query=True))

    often = {stem for unit in units(common) for stem in unit.stems}
    said = units(message)
    frequencies = {stem: 40 if stem in often else 1 for unit in said for stem in unit.stems}
    selected, _counted, _dropped = lexstore.select_query_units(
        said, frequencies, 1000, working_set_runtime.lexical_term_budget(turn),
    )
    assert len(selected) == working_set_runtime.ACTIVATION_LEXICAL_MAX_TERMS
    return {stem for unit in selected for stem in unit.stems}


ORDINARY = "meter depot calibration quote harbour lantern"


def test_the_question_keeps_two_words_beside_a_log_of_rarer_words() -> None:
    log = " ".join(f"zq{letter}{other}" for letter in "abcdefgh" for other in "abcdefgh")
    message = f"{log}\n{ORDINARY}"
    question = {stem for unit in bm25.token_units(ORDINARY, query=True) for stem in unit.stems}
    assert not question & _asked_for(message, ORDINARY, ""), "without its places the log takes every one"
    assert len(question & _asked_for(message, ORDINARY, message)) == 2


def test_rare_words_in_the_middle_come_before_the_ordinary_words_of_both_ends() -> None:
    ordinary = [f"{kind}{letter}" for kind in ("harbour", "lantern", "depot", "quote") for letter in "abcdefghijklm"]
    rare = [f"zq{letter}" for letter in "abcdefghij"]
    message = " ".join([*ordinary[:26], *rare, *ordinary[26:]])
    assert set(rare) <= _asked_for(message, " ".join(ordinary), message)


def test_a_name_in_the_question_has_a_place_beside_more_names_in_the_log() -> None:
    names = [f"Relay {n}" for n in range(working_set_resolve.MAX_ANCHORS + 30)]
    candidates = [
        replace(
            _facts(name, evidence=("exact_alias",), exact_alias_phrases=(name.casefold(),)),
            name_span=(2 * number, 2 * number + 2), name_span_segment="turn",
        )
        for number, name in enumerate([*names, "Zinc meter"])
    ]
    start = 2 * len(names)
    tokens = tuple(token for name in [*names, "Zinc meter"] for token in name.casefold().split())
    resolution = working_set_resolve.resolve(candidates, turn_tokens=tokens, last_piece_from=start)
    assert resolution.anchors[0].title == "Zinc meter"


# The engine hands a long message back to Python.


def test_the_door_leaves_a_message_of_more_than_one_piece_to_python() -> None:
    """`test_read_engine_settings.py` shows the same for the frame that the engine reads."""
    assert read_door_recall.known_refusal({"turn": f"{LOG}\n\n{QUESTION}"}) == "surface"
    assert not read_door_recall.read_in_pieces(QUESTION)


# The earlier messages that travel with a turn.


@pytest.mark.parametrize("cut", [
    lambda text, limit: working_set_conversation._ends(text, limit)[0],
    hook._cut_to_ends,
], ids=["server", "hook"])
def test_a_cut_message_keeps_its_question_and_no_part_of_a_word(cut) -> None:
    short = cut(f"{STORY * 5}{QUESTION}", 600)
    assert len(short) <= 600
    assert short.startswith("The boiler room") and short.endswith(QUESTION)
    token = "k9" * 250
    for text in (f"{STORY}{token}", f"{token} {STORY}", f"{STORY}{token} {QUESTION}"):
        kept = cut(text, 300)
        assert len(kept) <= 300
        if not text.startswith(token):
            assert "k9" not in kept
    assert cut("short", 300) == "short"


def test_the_hook_and_the_server_cut_alike() -> None:
    for text in (STORY * 5, JAPANESE * 9, LOG * 4, "x" * 2000):
        assert hook._cut_to_ends(text, 600) == working_set_conversation._ends(text, 600)[0]
