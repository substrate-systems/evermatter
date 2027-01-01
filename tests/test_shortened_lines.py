"""A line that is shortened in a recall says that it goes on, so its lost qualification is not read as absent."""

from __future__ import annotations

from evermatter import records_rows, working_set
from evermatter.working_set_state import bounded_statement

INSTRUCTION = (
    "The charger fits the socket on the lamp above the kiln shelf. Use it only with the grey collar. "
    "Never connect it directly."
)


def test_a_cut_line_ends_at_a_whole_sentence_and_says_it_goes_on() -> None:
    assert bounded_statement(INSTRUCTION, 80) == "The charger fits the socket on the lamp above the kiln shelf. …"


def test_a_cut_line_with_no_sentence_end_ends_at_a_whole_word() -> None:
    line = bounded_statement("glaze " * 40, 80)

    assert line.endswith("glaze …") and len(line) <= 80


def test_a_line_that_fits_is_served_as_it_is() -> None:
    assert bounded_statement(INSTRUCTION, len(INSTRUCTION)) == INSTRUCTION


def test_a_cut_never_leaves_part_of_a_link() -> None:
    line = bounded_statement("The spare collar is kept beside the [[Blue cabinet in the back room]] downstairs.", 55)

    assert line == "The spare collar is kept beside the …"


def test_a_row_value_of_a_few_sentences_is_whole_in_a_reply_that_is_cut_later_and_goes_on_in_another() -> None:
    row = {"id": "a", "use": INSTRUCTION}
    with working_set.named_size(None):
        assert dict(records_rows._row("c", row, (), ("use",), False).values) == {"use": INSTRUCTION}
    [(_, value)] = records_rows._row("c", row, (), ("use",), False).values
    assert value == bounded_statement(INSTRUCTION, records_rows.UNCUT_VALUE_CHARS) != INSTRUCTION
