"""Tests for direction C's language-set prompt in benchmarks/speech_languages/run.py."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmarks" / "speech_languages"))

import run  # noqa: E402


class SpecialTokens:
    """Stands in for the model's Hugging Face tokenizer: only the special-token lookup the prompt needs."""

    def token_to_id(self, token: str) -> int:
        return {"<|startoftranscript|>": 1, "<|transcribe|>": 2, "<|et|>": 10, "<|en|>": 11}[token]


class PromptModel:
    max_length = 448


def test_the_library_builds_every_window_prompt_with_the_whole_language_set():
    # A copy that only shadowed an attribute the library never reads would decode one language and look the same.
    Tokenizer = pytest.importorskip("faster_whisper.tokenizer").Tokenizer
    WhisperModel = pytest.importorskip("faster_whisper.transcribe").WhisperModel
    tokenizer = Tokenizer(SpecialTokens(), multilingual=True, task="transcribe", language="et")

    prompt = WhisperModel.get_prompt(PromptModel(), run.with_prompt_languages(tokenizer, ["et", "en"]), [])

    assert prompt == [1, 10, 11, 2]
    assert WhisperModel.get_prompt(PromptModel(), tokenizer, []) == [1, 10, 2]


def test_a_one_language_case_gets_its_first_close_relative_as_the_wrong_extra_language():
    truth = {"regions": [{"kind": "speech", "language": "sk", "config": "sk_sk", "start": 0.0, "end": 9.0}]}
    relatives = {"sk_sk": ["cs_cz", "pl_pl"]}

    assert run.truth_prompt_languages(truth, relatives, {"sk", "cs", "pl"}) == ["sk", "cs"]


def test_a_mixed_case_names_its_main_language_first():
    truth = {"regions": [
        {"kind": "speech", "language": "en", "config": "en_us", "start": 0.0, "end": 3.0},
        {"kind": "speech", "language": "et", "config": "et_ee", "start": 3.0, "end": 20.0},
    ]}

    assert run.truth_prompt_languages(truth, {}, {"en", "et"}) == ["et", "en"]
