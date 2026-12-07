"""The declared script table: ISO 15924 codes per block, and the letter count the OCR decision reads."""

from __future__ import annotations

from evermatter import find_policy, text_scripts


def _japanese_or_not(text: str, kana_share: float) -> dict[str, int]:
    return text_scripts.with_japanese(text_scripts.letter_counts(text), kana_share)


def test_japanese_text_counts_its_han_and_kana_letters_as_one_script() -> None:
    counts = _japanese_or_not("東京タワーの展望台へ行く", kana_share=0.2)

    assert text_scripts.main_script(counts) == "Jpan"
    assert counts == {"Jpan": 12}


def test_han_text_with_one_stray_kana_stays_han() -> None:
    # One katakana letter among thirteen Han letters is under a share of one in five.
    counts = _japanese_or_not("這是一份中文文件的測試內容ー", kana_share=0.2)

    assert text_scripts.main_script(counts) == "Hani"
    assert "Jpan" not in counts


def test_the_punctuation_of_the_cjk_blocks_is_no_letter() -> None:
    assert text_scripts.letter_counts("「、。」・〒") == {}


def test_a_letter_in_no_declared_block_counts_as_other() -> None:
    counts = text_scripts.letter_counts("हिन्दी مرحبا")

    assert set(counts) == {text_scripts.OTHER_SCRIPT}


def test_a_full_width_latin_letter_is_latin() -> None:
    assert text_scripts.letter_counts("ＯＣＲ") == {"Latn": 3}


def test_every_declared_block_script_has_the_name_find_policy_reports() -> None:
    declared = {script for _start, _end, _name, script in text_scripts.SCRIPTIO_CONTINUA_BLOCKS}

    assert declared <= set(text_scripts.SCRIPT_NAMES)
    assert find_policy.dominant_script("かな") == "kana"
    assert find_policy.dominant_script("漢字") == "han"


def test_ascii_letters_and_other_scripts_count_side_by_side() -> None:
    assert text_scripts.letter_counts("abc Привет, 123") == {"Latn": 3, "Cyrl": 6}


def test_hiragana_and_katakana_vote_as_one_named_script() -> None:
    named = text_scripts.by_script_name(text_scripts.letter_counts("ひらがなカタカナ abc"))

    assert named == {"kana": 8, "latin": 3}
