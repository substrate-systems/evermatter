"""Hint terms pack whole into an engine's token budget, and the policy keeps room to generate.

Real code over stand-in tokenizers: a tokenizer here reads each byte of a term as one token.
"""

from __future__ import annotations

import copy

import pytest

from evermatter import media_models, speech_hints
from evermatter.speech_hints_catalogue import HintTerm


def _bytes(text: str) -> list[int]:
    return list(text.encode())


def _terms(*names: str) -> list[HintTerm]:
    return [HintTerm(name, "recording") for name in names]


def test_whole_terms_fill_the_budget_in_rank_order() -> None:
    packed = speech_hints.pack_terms(_terms("Vantor", "Kestrel Labs", "Mu 630"), 21, _bytes)

    # " Vantor, Kestrel Labs" is 21 bytes; adding ", Mu 630" would make 29.
    assert [entry.term for entry in packed.applied] == ["Vantor", "Kestrel Labs"]
    assert [entry.term for entry in packed.dropped] == ["Mu 630"]
    assert packed.text == "Vantor, Kestrel Labs"


def test_a_term_that_does_not_fit_ends_the_packing_so_a_shorter_lower_ranked_term_never_takes_its_place() -> None:
    packed = speech_hints.pack_terms(_terms("Vantor", "Kestrel Labs International", "Mu"), 15, _bytes)

    assert [entry.term for entry in packed.applied] == ["Vantor"]
    assert [entry.term for entry in packed.dropped] == ["Kestrel Labs International", "Mu"]


def test_a_model_whose_own_context_is_smaller_holds_the_budget_below_the_policys() -> None:
    policy = speech_hints.hints_policy()
    room = 300 - policy.prompt_tokens - policy.generation_tokens

    assert speech_hints.effective_budget(1000, context=300) == room
    assert speech_hints.effective_budget(1, context=300) == 1
    assert speech_hints.effective_budget(1000, context=10) == 0  # no room: the engine decodes without terms


def test_the_shipped_onnx_hints_are_off_and_the_faster_whisper_budget_leaves_room_to_generate() -> None:
    spec = media_models.model_spec("speech")
    policy = speech_hints.hints_policy()

    # The ONNX engine ships hints off until a corrected decoder: its budget is 0.
    assert speech_hints.engine_budget("decoding") == 0
    faster_whisper = speech_hints.engine_budget("faster_whisper")
    assert faster_whisper > 0
    assert policy.context_tokens - policy.prompt_tokens - faster_whisper >= spec["decoding"]["max_new_tokens"]


def test_an_engine_budget_that_leaves_fewer_tokens_to_generate_than_the_decoding_allows_is_refused_at_load() -> None:
    spec = copy.deepcopy(media_models.model_spec("speech"))
    hints = spec["hints"]
    most = hints["context_tokens"] - hints["prompt_tokens"] - spec["decoding"]["max_new_tokens"]
    spec["faster_whisper"]["hints"]["max_tokens"] = most
    media_models.check_entry("speech", spec)  # the largest budget that still leaves the allowance

    spec["faster_whisper"]["hints"]["max_tokens"] = most + 1

    with pytest.raises(ValueError, match=rf"faster_whisper\.hints\.max_tokens {most + 1} leaves"):
        media_models.check_entry("speech", spec)


def test_the_speech_manifest_pins_every_digest_with_a_real_sha256() -> None:
    """The recipe-3 artifact is published after review; until its digests replace the placeholders this fails."""
    spec = media_models.model_spec("speech")
    pinned = {
        **{f"source_files[{name}]": digest for name, digest in spec["source_files"].items()},
        **{f"external_files[{name}]": digest for name, digest in spec["external_files"].items()},
        "artifact.digest": spec["artifact"]["digest"],
        "artifact.asset_digest": spec["artifact"]["asset_digest"],
    }

    unpinned = {name: value for name, value in pinned.items() if not _is_sha256(value)}

    assert unpinned == {}


def _is_sha256(value: object) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(char in "0123456789abcdef" for char in value)
