"""Fail unless the pinned speech decoder's cached decode equals its fresh-state decode on a long prompt.

Usage: python check-speech-cache.py <wav>

The CPU speech engine feeds the prompt once and then one token per step through the
decoder's KV cache. A decoder artifact whose cache path computes wrong logits loses
speech that the same weights transcribe with a fresh state, so the gate decodes a
prompt much longer than the engine's own both ways: cached, as the engine runs it,
and with a brand-new decoder state recomputing the whole sequence at every step.
Every step's logits row must match, and the two decodes must choose the same tokens.

The artifact ships no tokenizer, so the long prompt is built from the model's own
text tokens of a first decode of the sample. The Cloud image build runs this with
networking off; it is the proof that the pinned speech artifact's KV cache is the
same decode as a full recompute (`cloud-multimodal-processing`).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

from evermatter import media_models, onnx_asr_runtime

#: The largest absolute difference one decoder step's logits row may show between
#: the cached and the fresh-state decode; float rounding alone stays well under it.
MAX_LOGIT_DIFF = 1e-3

#: A decode that ends sooner proves nothing about the cache beyond the prompt.
MIN_STEPS = 5

#: Text tokens of the first decode that the long prompt repeats, so the cache
#: carries far more context than the engine's own prompt ever does.
LONG_TEXT_TOKENS = 24


def main(wav: Path) -> int:
    backend = onnx_asr_runtime.OnnxWhisperBackend()
    backend._load()
    whisper = backend._model.asr
    rate = backend.spec["sample_rate"]
    window = onnx_asr_runtime.decode_audio(wav, rate)[: rate * 30]
    encoding = whisper._encode(window[None], np.array([len(window)], dtype=np.int64))
    language = backend._language_ids["en"]
    base_prompt = [backend._start_token, language, *backend._prompt_tokens]
    policy = backend.spec["decoding"]

    def decode(step, prompt: list[int]) -> onnx_asr_runtime.Decoded:
        return onnx_asr_runtime.decode_window(
            step, prompt, policy=policy, suppressed=backend._suppressed,
            begin_suppressed=backend._begin_suppressed, end_token=backend._end_token,
            timestamp_begin=backend._timestamp_begin, max_initial_timestamp=backend._max_initial_timestamp,
            detokenize=backend._text, temperature=0.0, rng=np.random.default_rng(0),
        )

    first = decode(backend._step(encoding), list(base_prompt))
    text_tokens = [token for token in first.tokens if token < backend._timestamp_begin]
    if not text_tokens:
        print("FAIL the first decode produced no text tokens to build the long prompt from", file=sys.stderr)
        return 1
    repeated = (text_tokens * (LONG_TEXT_TOKENS // len(text_tokens) + 1))[:LONG_TEXT_TOKENS]
    generation = json.loads((media_models.ensure_media_model("speech").root / "generation_config.json").read_text(encoding="utf-8"))
    prompt = [int(generation["prev_sot_token_id"]), *repeated, *base_prompt]

    cached_step = backend._step(encoding)
    calls: list[tuple[list[int], np.ndarray]] = []

    def recording(tokens: list[int], state: object):
        logits, state = cached_step(tokens, state)
        calls.append((list(tokens), np.asarray(logits, dtype=np.float64).copy()))
        return logits, state

    def fresh(tokens: list[int], state: object):
        logits, _ = whisper._decode(np.asarray([tokens], dtype=np.int64), whisper._create_state(), encoding)
        return logits[0, -1], None

    cached = decode(recording, list(prompt))
    recomputed = decode(fresh, list(prompt))
    failures: list[str] = []
    if len(calls) < MIN_STEPS:
        failures.append(f"the cached decode ended after {len(calls)} steps, too few to prove the cache")
    worst = 0.0
    worst_step = -1
    for index, (tokens, cached_logits) in enumerate(calls):
        fresh_logits, _ = fresh(tokens, None)
        gap = float(np.max(np.abs(np.asarray(fresh_logits, dtype=np.float64) - cached_logits)))
        if gap > worst:
            worst, worst_step = gap, index
    if worst > MAX_LOGIT_DIFF:
        failures.append(f"step {worst_step}: cached and fresh-state logits differ by {worst:.3e}")
    if cached.tokens != recomputed.tokens:
        failures.append("the cached and fresh-state decodes chose different tokens")
    for failure in failures:
        print(f"FAIL {failure}", file=sys.stderr)
    if failures:
        return 1
    print(f"ok {len(calls)} steps, worst logit gap {worst:.3e}")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
