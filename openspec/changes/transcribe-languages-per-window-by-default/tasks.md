## 1. Speech engines

- [x] 1.1 faster-whisper: pass `multilingual=True` by default; record each window's detection through the shallow-copy proxy and the `forward` subclass; give each segment its window's language and top probability
- [x] 1.1a faster-whisper batched: resume an early-stopped window's tail with fresh detection (thresholds and round limit in policy data); clamp a resumed segment's end to its window's speech end
- [x] 1.1b faster-whisper batched path: hold back a weak, isolated change of language (top probability below the policy's `switch_probability`, and the next main window of the batch returning to the previous language; a batch's last window keeps its own top-1); the first window compares with the language the library resolved, a tail with its own window; flag a held-back window `language_uncertain`; the sequential path and the ONNX loop apply no rule; the checked reprocess applies the same rule from the recorded language
- [x] 1.1c faster-whisper: decode in batches on CPU at the policy's `cpu_batch_size` (0 selects the sequential path, which stays the fallback after a CUDA or host out-of-memory error); before the held-out run, measure wall time and peak memory per hour of audio on development cases, on the GitHub-hosted runner of the held-out protocol's amendment 17, with the product's CPU model at batch sizes 4 and 2 against the sequential path, freeze the largest size that decodes no slower than the sequential path with at most twice its peak memory, and stop for the owner's choice if neither does
- [x] 1.1d faster-whisper batched path: the batch's last window looks ahead to the next batch's first window, detected once on that window's features and reused for its own batch; a tail of that window looks ahead the same way; the recording's last window keeps its own top-1
- [x] 1.1e faster-whisper batched path repairs: never hold to a language below `hold_min_probability` unless the window's top-1 is also below `hold_min_top_probability`; use `tail_switch_probability` for tails and `last_window_probability` for the recording's last window; decode a compression-looping window once more in its top-1 when held and that top-1 reaches `hold_min_top_probability`, and otherwise in the previous window's language only when the window scores it at least `hold_min_probability`, keeping the first decode when the second still loops and flagging a kept loop `repetition` over its window; decode a held looping tail once in a confident top-1 and drop a still-looping tail's text, with no language, as `text_dropped`; start a segment at its first timestamp and move a restored start within `start_snap_seconds` of a removed span to the next interval of the recording's whole voice-activity list
- [x] 1.1f record each tail-resume forward call's tail count, generated tokens and seconds on the windows it produced
- [x] 1.2 Pin `faster-whisper>=1.2.1,<1.3` and add a test on the real library that fails when either hooked call site moves
- [x] 1.3 ONNX: detect in every spoken window; carry each segment's language in the segment and the resume record
- [x] 1.3a ONNX: after a single-timestamp ending, continue from that timestamp; advance by the whole window when that makes no progress
- [x] 1.3b ONNX: when a decoding window would open on noise, start it at the voice-activity filter's next speech onset instead; a window that opens on speech is unchanged, and both decoding revisions move because the shift changes the decode under either switch
- [x] 1.4 mlx-whisper: record `asr_language_mode: single` under the default; keep refusing `multilingual: true`

## 2. Facts and precedence

- [x] 2.1 Derive `asr_languages`, `asr_language`, `asr_language_probability` and `asr_language_spans` from per-segment languages, with one function for every engine and for multitrack merges
- [x] 2.2 Record no language for a recording with no decoded speech
- [x] 2.3 Record `asr_flags` for `repetition`, `language_uncertain` and `text_dropped`; declare `compression_ratio_threshold` explicitly in the faster-whisper policy and pass it to the decoder; put the thresholds, span limit and flag bound in `media_models.json` under new policy revisions
- [x] 2.3a Record `language_mixed` from slices of each window's encoder output when the policy declares a slice length (slice length and probability in policy data); on ONNX only when its decoder graph accepts a shorter encoder output
- [x] 2.3b Ship faster-whisper with no slice length and no voice-activity-group detection, since the first held-out run found `language_mixed` below its precision bar; a benchmark policy patch turns either back on
- [x] 2.4 Resolve the precedence with an omitted mode as the default; pin only from `asr_language_requested` and `asr_language_mode_requested`; keep the older multilingual pin readable
- [x] 2.5 Make `AsrFacts.from_payload` ignore unknown fields

## 3. Reprocess and downstream

- [x] 3.1 Add `check_languages` to reprocess: detect over the engine's windows on its VAD speech without decoding; keep the transcript unless another language holds the policy's minimum speech seconds; record `asr_language_check` with the result, speech model and detection settings
- [x] 3.2 Add the `reprocess` log entry and `extraction_replaced_at` to the publish batch when text is replaced, and refresh the Source's due-state rows after the commit, for speech and for supplied text
- [x] 3.3 Add the `outdated` derivative reason to source coverage, keyed on `extraction_replaced_at`, with its fix text
- [x] 3.4 Add the `single_language_transcript` audit family, registered in attention and out of the default union, including sidecars with no `asr_language_source`; give each finding its engine's action
- [x] 3.5 Carry the speech facts in `source_coverage.describe`, with spans and flags bounded per Source, and the check-before-compiling warning for a listed Source

## 4. Surfaces and guidance

- [x] 4.1 `process_media`: keep an omitted `multilingual` distinct from `false` on MCP, REST and CLI; accept `check_languages` on `reprocess` and refuse it with a language code or `multilingual: false`; regenerate schema fixtures and hosted pins
- [x] 4.2 Scaffold: drop the language question from the media skill; compile in the spoken language with original lines next to any translation; revise outdated notes in place; name the new audit family and its checked reprocess; keep an attached result's `asr` to the fields the attach schema accepts. Regenerate the plugin copies
- [x] 4.3 Add a user note

## 5. Proof

- [x] 5.1 Add one public fixture with three languages, one in a non-Latin script and none from the development pair, with a phrase per passage, to `tests/fixtures/media-samples`; assert its per-span languages and phrases in `scripts/check-media-samples.py`
- [ ] 5.2 Run the held-out decision run, including a close language pair, under the frozen protocol in `benchmarks/speech_languages/protocol-heldout.md`; its gates are the pass/fail criterion; record it
- [ ] 5.3 Iterate the ONNX engine on the development set; change its default only if per-window detection with the continued windows passes the held-out run's ONNX gate for accuracy and CPU cost per hour of audio
- [ ] 5.4 Measure diarization only on excerpts with a hand-written who-spoke-when key, and state that scope in the record
