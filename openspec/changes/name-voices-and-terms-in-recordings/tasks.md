## 1. Speakers by default

- [ ] 1.1 Make an unset `EVERMATTER_DIARIZE` mean on where the sidecar is installed. Keep the falsy values and `diarize: false` as off. Test a host with and without the sidecar. Failure it catches: an install without the sidecar fails every recording, or a falsy value still diarizes.
- [ ] 1.2 Add `min_print_seconds` and `recurring_after` to the speaker policy in `media_models.json`, beside the existing matching thresholds, with a source line.

## 2. Recurring unknown voices

- [ ] 2.1 Add the voice-print store beside the profile store, register it in the registry of state files, and store each unmatched cluster above `min_print_seconds`. Join a print to an earlier voice under the profile matching rules.
- [ ] 2.2 Raise one `recurring_unknown_voice` audit finding when a voice reaches `recurring_after` recordings, with sample lines and times. Register the category where the audit registers categories.
- [ ] 2.3 Handle the owner's three answers: enrol and relabel with page history, dismiss until the next recording, forget and delete the prints. Test that an agent call cannot answer it for the owner.
- [ ] 2.4 Delete a voice's prints with the removal of its last recording. Test against the removal path when `remove-saved-source` has merged; until then, test the store's own delete by Source ref.
- [ ] 2.5 Test with invented voices: two recordings of one synthetic or public-domain speaker raise one finding; two different speakers raise none; a short cluster stores no print. Failure it catches: a false recurrence asks the person to name a stranger, or a real one is never raised.

## 3. Speech terms

- [ ] 3.1 Add the `speech-terms` registry with an empty core pack and the vault overlay, and its `schema_memory` subject with propose and save.
- [ ] 3.2 Pass the terms as `hotwords` on the batched and the sequential faster-whisper path. Record `asr_terms`, the count used and the count dropped. Record `unsupported-engine` on onnx-asr and mlx-whisper.
- [ ] 3.3 On one public recording that says an uncommon proper noun, compare the transcript with and without the term. On two public recordings that never say the terms, check that no term appears with the terms on. Run on the laptop. Failure it catches: the hint has no effect, or it puts words into speech that never said them.

## 4. Profiles linked to people and search by speaker

- [ ] 4.1 Add `entity` to the profile, check the trait when linking, follow a rename, and drop the link when the page goes.
- [ ] 4.2 Return the speaker's lines with times from a speaker-scoped `find`, with and without a query, within the reply's line limit. Match a linked page's title and aliases.
- [ ] 4.3 Add the link to `enroll-speaker` and the console screen. Test a link to a page without the `person` trait. Failure it catches: a profile points at a company or a topic.

## 5. Restore estimate and the deferred defects

- [ ] 5.1 Keep the last restores' throughput in a state file, load it on start, and add `waited_seconds` and `queue_position` while a restore waits for its slot. Test across a restart. Failure it catches: the first read after a restart says `unknown` although restores finished earlier.
- [ ] 5.2 End the worker and requeue once with sequential decoding pinned after a CUDA out-of-memory error. Reproduce on the laptop GPU with a batch size above its memory. Failure it catches: the fallback crashes on a broken device context and the recording gets no transcript.
- [ ] 5.3 Keep a word that overlaps a window boundary once. Test with a recorded window pair that returns the word twice.
- [ ] 5.4 Decode without resumption when the token check fails, and record `asr_resume: unavailable`. Test with a tokenizer whose tokens differ. Failure it catches: a faster-whisper update fails every GPU transcription.

## 6. Proof and ship

- [ ] 6.1 On the laptop, process one public recording with several speakers end to end through the real service with the sidecar installed: turns present, an enrolled synthetic profile matched, a second recording raising the finding, the answer relabelling both.
- [ ] 6.2 Measure the diarization cost on one recording of at least 30 minutes on a CPU-only run and on the GPU. If the CPU cost is out of proportion, return to the design before shipping (design, Risks).
- [ ] 6.3 Update the shipped media skill, the reference page and the generated files: the default, the review item, the speech terms and the restore wait. Add the user note.
- [ ] 6.4 Get the blind review of the finished change; the voice-print store and its deletion are reviewed as stored data.
- [ ] 6.5 Release, then on the personal server: check that a new recording gets turns with the owner named, and that `asr_terms` reads `applied` once the vault lists terms. Running the change over earlier recordings is the person's separate decision.
- [ ] 6.6 Archive this change with `openspec archive`, with the strict gate before and after.
