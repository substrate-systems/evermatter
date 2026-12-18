## Why

A recording where speakers switch between languages for long stretches, such as a Spanish interview with a ten-minute answer in German, comes out wrong in one of them. The speech engine picks one language for a whole window of up to 30 seconds, and voice-activity detection packs speech from both languages into one window. So the default mode writes the second language as invented text in the first, or as a translation into it. The declared multilingual mode detects per window too, so it gives the same text. Search and recall then cannot find what was said in the lost language.

## What Changes

- A process or reprocess request can declare a set of languages, such as Spanish and German, as `languages`. The set pins on the recording like a language. `language` keeps one code, and the deployment's language setting keeps one code.
- Only the faster-whisper engine reads a set. On an engine that reads one language per file (onnx-asr, mlx-whisper), the request is refused before a job is queued.
- With a set of two or more languages, the speech stage detects the language of each short speech window, limited to the set. A short window does not vote and is not detected, and a switch needs a clear lead, so noise and a stray word keep the current language. A recording of only short phrases takes the set's likeliest language.
- When a switch happens, each run of one language is decoded with that language forced. When none does, the recording decodes as today, forced to its one language.
- Without a declared set, decoding stays as it is today, and the bare multilingual mode keeps its meaning.
- Short phrases in the other language, and the stretch just after a switch, keep the current language, as today. The text says so.
- Every threshold lives in the decoding policy data. The sidecar records the languages, how much speech each one holds, the rule that chose the opening language and how many windows voted.
- The shipped media skill and the writing reference tell an agent to declare `languages` when the person names two or more languages, and to keep the multilingual mode for unknown languages.

## Capabilities

### Modified Capabilities

- `automatic-media-processing`: a declared language set, and decoding per run of one language within it.

## Impact

- `src/evermatter/extract.py` (the speech stage and the engine choice), `src/evermatter/language_runs.py`, `src/evermatter/media_models.json` (policy data), the sidecar's ASR facts, the process and reprocess request schemas, the `evermatter-media` skill and `references/writing.md`.
- Hosts that run faster-whisper only. A Cloud host (onnx-asr) and a Mac (mlx-whisper) refuse a set.
- A recording uses the path only when a process or reprocess request declares a set, or a pin from one does. Recordings that arrive without such a request (uploads, drops, sync, reconcile) decode as today. A recording already transcribed changes only through an explicit reprocess.
- The `media` extra's floor rises to faster-whisper 1.2, the release line the decoding policy is checked on.
- Cost: one detection pass per declared-set recording, one encode per voting window. A recording that switches decodes one clip per run, so its decode work grows with its number of runs. Task 3.2 measured it on CUDA and the CPU; the CPU result narrows the user note to computers with an NVIDIA GPU, and the design's Risks state the cost.

## Deferred

- Which existing recordings to reprocess: an operator decision.
- A set declared by the deployment or operator, refused at startup on an engine that reads one language per file. It would reach recordings that arrive without a request, and each would pay the detection pass; it is its own change.
- Discovery of a recording's languages without a declaration, and a look-back at a switch.
- Engines other than faster-whisper. They keep the existing refusal for the multilingual mode.
