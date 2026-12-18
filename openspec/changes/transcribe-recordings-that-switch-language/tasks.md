## 1. Declaration

- [x] 1.1 Accept `languages` on the process and reprocess requests; refuse it beside `language` or the multilingual mode, refuse a list in `language`, refuse an unpublished code; pin it on the sidecar.
- [x] 1.2 Keep `EVERMATTER_ASR_LANGUAGE` to one code and the bare multilingual mode to today's per-window detection; neither declares a set.
- [x] 1.3 Add `window_seconds`, `detection_batch`, `detection_batch_cpu`, `min_vote_seconds`, `switch_margin`, `max_gap_seconds` and `max_run_seconds` to the faster-whisper policy in `media_models.json`, with a source line; reject `max_run_seconds` over 30.

## 2. Detection and decoding

- [x] 2.1 Detection pass: voice-activity detection, windows, encoder detection of voting windows only (all windows when none votes), batched on CUDA and one at a time on the CPU, the set's probabilities per window.
- [x] 2.2 Assignment on the model's own probabilities: opening language from the first voting window that gives one language the switch lead, voting length, switch lead; runs within the gap and run bounds; no switch means today's path, forced to the one language; no voting window means the set's language with the most probability-weighted seconds.
- [x] 2.3 Decode each language's runs as clips with the language forced (batched on CUDA, sequential on CPU and after a GPU memory failure); merge lines in time order.
- [x] 2.4 Sidecar: `asr_languages` with seconds per language from the detection windows on every path, summed across tracks; `asr_language` the language with the most; an empty probability for a set.
- [x] 2.6 Refuse `languages` at request time when the configured engine reads one language per file; record `asr_language_rule` and `asr_voting_windows`; give every code zero seconds with no speech. Tests per path.
- [x] 2.7 Update the `evermatter-media` skill ("Declaring the language", "Faulty transcripts"), `references/writing.md` and the request field descriptions to name `languages` for a set; raise the faster-whisper floor to 1.2.
- [x] 2.5 Tests: assignment on planted window probabilities (a long switch, a short burst, a weak lead, a gap, no voting window); the request and policy refusals; a set-less recording and a deployment value with several codes run no detection pass; short windows are not detected; the CPU detects one window at a time.

## 3. Proof

- [x] 3.1 Offline, through the branch's `extract_text` on the real faster-whisper library, on real mixed speech and on every scanned one-language recording, whole: today's decode against the new path. Pass: each long stretch is in its own language, the new path adds no stray-language or stock line that today's decode does not have, and, aligned word by word with today's decode outside the switched stretches, it drops no more words than today's decode drops; record the runs privately.
- [x] 3.2 Measure the detection pass and the decode against today's decode through `extract_text` on the real library, on CUDA and on the CPU path, for a recording that switches and one that does not; record the cost on both, and record the runs privately. If the CPU path takes more than twice today's decode on a recording that does not switch, narrow the user note to computers with an NVIDIA GPU before merge. 3.1 and 3.2 gate the merge.
- [x] 3.4 Real-model check: an agent that reads the shipped media skill and is asked to transcribe a recording in two named languages declares `languages`.
- [x] 3.3 Scoped tests, ruff, OpenSpec strict gate and the privacy gate.

## 4. Delivery

- [ ] 4.1 PR with a user note; blind review; merge and release.
- [ ] 4.2 Ask the operator which recordings to reprocess with a set, and state the cost of task 3.2 in the question; do only what the operator chooses. After each reprocess, compare `asr_languages` with the languages the operator expects; where a one-language recording shows seconds in another language, reprocess it with its one `language`.
- [ ] 4.3 Archive the change after delivery.
