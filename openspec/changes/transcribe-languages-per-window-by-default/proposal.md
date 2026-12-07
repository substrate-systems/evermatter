## Why

The speech stage detects one language per recording, then forces that language on every decoding window. A recording that switches language part-way comes out in the first language: Whisper writes the later speech as a translation into that language, so the transcript reads as fluent text that nobody said. The sidecar names one language and gives no sign of the problem. All three engines behave this way: faster-whisper by default, and the ONNX engine (Cloud) and mlx-whisper (Macs) always. The latter two refuse the opt-in `multilingual` mode.

Three more gaps let such a transcript spread:

- A recording with no detected speech still records a language with a probability, though the engine guessed it from silence.
- The compile step that turns a transcript into notes sees no speech facts, so it cannot tell a doubtful transcript from a good one.
- Reprocessing a recording replaces its text but leaves the notes compiled from the old text unflagged. Nothing lists the recordings that the one-language rule may have damaged.

The agent guidance asks the user "One language or several?" before processing. People should not have to know or declare the languages in a recording.

## What Changes

- **Per-window detection is the default.** With no requested, pinned or configured language, faster-whisper detects the language in every decoding window and decodes each window in its own language. It reuses the encoder output that decoding already computes. A requested, pinned or configured language still forces one language. The `multilingual` parameter stays accepted: `true` is now the default, and `false` asks for one language detected once.
- **The ONNX engine ships with both of its new mechanisms switched off.** Per-window detection and the continuation of an early-stopped window are policy switches on the ONNX engine, set to false, so its default decode is unchanged. The held-out run's gate O decides a later change that turns them on, once it shows the per-window ONNX decode holds on each CPU architecture that Cloud runs.
- **A language change needs a confident or confirmed window.** faster-whisper now decodes in batches on CPU as well as on CUDA. In a batch, a weakly detected change of language is held back only when the next window returns to the previous language. One weak window then does not flip a one-language recording, and a change into a language that the model detects with low confidence still goes through. A held-back window is flagged for the reader.
- **A window that stops early is continued.** Whisper often ends a window early where the speech changes language, and the pipeline drops the rest. The batched pipeline now decodes that rest again, with its own language detection. The ONNX loop continues from the last timestamp instead of skipping to the window's end. The sequential faster-whisper path, now only the fallback after a CUDA out-of-memory error, keeps its smaller, stated loss.
- **The sidecar says what was heard.**
  - `asr_languages` gives each language's share of the speech seconds.
  - `asr_language_spans` gives bounded, merged time spans per language.
  - `asr_language` names the language with the largest share.
  - A recording with no speech records no language.
- **Doubtful passages are flagged.** The sidecar records windows whose language confidence was low, windows whose parts were heard as different languages, and segments that repeat or compress far beyond normal speech.
- **Default mode is not a pin.** A per-window default does not pin a language mode on the sidecar. Only an explicit request pins one.
- **mlx-whisper keeps one language per file.** It records that it did, and the audit finding names the way out: give a language, or reprocess on another engine. This holds until a run on Apple hardware proves per-window detection there.
- **The compile proposal carries the speech facts.** For a media source it carries the languages, spans and flags, so the compiling agent writes notes in the spoken language and treats flagged passages with care. For a recording that the audit lists, it warns the agent to check the languages before compiling.
- **A new audit finding lists damaged candidates.** It names speech sources transcribed under the one-language rule, including those from before the sidecar recorded a language source, and offers each engine's way out.
- **A reprocess can check first.** A reprocess with `check_languages: true` detects the languages before decoding and keeps the existing transcript unless another language holds a policy minimum of speech. A plain reprocess decodes again, as today.
- **A text-changing reprocess is traceable.** It writes a page history entry and stamps the sidecar with `extraction_replaced_at`. Notes compiled before that stamp become outdated, and the finding names them for revision in place. `ingested_into` is kept, so no duplicate note is invited. This covers supplied transcript text as well as speech recognition. Replacements made before this change raise nothing.
- **Agent guidance stops asking about languages.** It compiles in the spoken language, keeps original lines next to any translation, and revises flagged notes in place.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `automatic-media-processing`: language precedence, the per-window default, continued windows, the sidecar's speech facts and flags, the engine-support rule, the checked reprocess, the compile proposal's facts and warning, and the history entry and replacement stamp on a text-changing reprocess.
- `command-surface`: `multilingual` defaults to per-window detection, and `false` asks for one language. `reprocess` accepts `check_languages`.
- `attention-queue`: the `outdated` reason for notes compiled from replaced text, and the audit finding for one-language transcripts with its action per engine.

## Impact

- `src/evermatter/extract.py`, `src/evermatter/onnx_asr_runtime.py`, `src/evermatter/asr_facts.py`, `src/evermatter/preserve.py`, `src/evermatter/media_worker.py`, `src/evermatter/prior_extraction.py`, `src/evermatter/source_coverage.py`, the audit and review-queue modules, and `src/evermatter/media_models.json` (new policy revisions).
- The skill scaffold (`evermatter-media`, `references/writing.md`) and its generated plugin copies; the tool description of `process_media`, with its schema fixtures and hosted pins.
- `benchmarks/speech_languages/`: a real-model evaluation on public multilingual speech. A bilingual public fixture joins the real-model media gate in the Cloud image.
- Existing transcripts keep their text until an owner or agent reprocesses them through the checked path.
