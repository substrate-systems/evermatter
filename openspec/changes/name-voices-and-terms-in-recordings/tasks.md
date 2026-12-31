## 1. Replay the failing cases before building

- [x] 1.1 Confirm that the restorative fix that makes the voice embedder load has merged, and build on its branch point. Do not repeat its readiness, `unavailable`, folding or no-turn changes.
- [x] 1.2 Replay the two hard cases with today's code on public or synthetic audio: a far-field speaker matched against a profile enrolled from close speech, and a line that spans a short interjection by another speaker. Use a public multi-speaker corpus with headset and distant channels, or mix a far-field interjection into a public recording. Record the cluster scores, the turn scores and the labels. Failure it catches: the build fixes cases that do not reproduce, or misses the real ones.
- [x] 1.3 Diagnose the restoring-wait complaint from the service's media log before building section 6: which case the answer was in (no throughput after a restart, or a wait for the slot) and what held the slot. If the cause is neither, return to the design (D12).

## 2. Matching

- [x] 2.1 Move every speaker threshold into the speaker policy in `media_models.json` with a source line: today's values for the existing thresholds, the product choices with their reasons, and no turn or join values. Keep the `EVERMATTER_VOICE_*` overrides. Make a profile's stored threshold an override only.
- [x] 2.2 Embed every cluster and turn of a recording in one model load and one decode of the audio.
- [x] 2.3 Give a profile several centroids: match by the best centroid, and add a sample to the nearest centroid under `print_join` and `print_margin`, else as a new centroid. Keep the join off while the policy lacks `print_join` or `print_margin`, folding into the primary centroid as today. Migrate each single centroid, keep writing `centroid` as the centroid with the most samples and `samples` as that centroid's count, and refuse a write after a failed read of an existing store file. A missing file is an empty store. Failure it catches: a rollback to a retained release matches no profile or folds with the wrong weight, or a failed read wipes every profile.
- [x] 2.4 Match each turn of an anonymous cluster above `min_turn_seconds` against every profile under `turn_threshold` and the margin, only while the policy holds both values. Test with task 1.2's far-field case, with and without the values. Failure it catches: a far-field voice stays anonymous, a turn of another speaker takes the owner's name, or turns are matched on a guessed value.
- [x] 2.5 Split a line that overlaps another speaker's turn for at least `min_split_seconds`: by word timing where the engine returns it, else by decoding the parts as clips. Leave the line whole under the larger overlap when a part gives no text. Count both outcomes in the sidecar. Test with task 1.2's interjection. Failure it catches: an interjection inside a long line keeps the other speaker's label.
- [ ] 2.6 Calibrate on the AMI Meeting Corpus after checking its licence. Pick values on its train and dev meetings, and confirm them once on its held-out test meetings. Run with one enrolled profile and with several, including profiles that hold a headset and a distant centroid. Build calibration prints with the record's `min_print_seconds` and `named_share`, as production builds them. Measure false joins and misses for prints, and wrong names and misses for clusters and turns, also among the other distant speakers. Pick `turn_threshold`, `min_turn_seconds`, `print_join` and `print_margin`, and any lower naming thresholds, by D4's lowest-value rule. Write them into the policy only when the test meetings confirm the rate. If the test meetings name more wrong speakers than today's rule, leave the new values absent and today's values in place, so today's cluster rule alone names speakers. The run is done and is not repeated. A later change adds or drops the values by the conditions in D4.

## 3. Voice prints and recurring voices

- [x] 3.1 Add `evermatter voice-prints on`, with the disclosure, a typed confirmation that refuses without a terminal and a recorded `consent_at`, and `off`, which deletes every print with counts. Failure it catches: an agent's one-line shell call turns prints on.
- [ ] 3.2 Add the voice-print store: SQLite with `secure_delete`, `rebuildable=True` in the registry, a `clear` entry keyed by Source ref in the state-file registry of `remove-saved-source`, and the sweep at each print write and worker start that deletes expired one-recording voices and every print whose Source ref no longer resolves. Store prints only while prints are on, never for a cluster whose named turns reach `named_share`, and otherwise from its unnamed turns when they hold at least `min_print_seconds`. Join prints by D4, never within one recording. While the policy lacks `print_join` or `print_margin`, store no print, and have `voice-prints on` say that recurring voices wait for calibrated values.
- [ ] 3.3 Delete a recording's prints at once when its Source is removed, through the removal path of `remove-saved-source`. This task waits for that change to merge; the rest of section 3 does not, and the sweep covers every other removal.
- [x] 3.4 Replace a recording's prints when it is diarised again, carrying each voice by turn overlap.
- [x] 3.5 Raise one `recurring_unknown_voice` item at `recurring_after` recordings, with sample lines, and show each recording only to a caller that can see it. Register the category where the audit registers categories.
- [x] 3.6 Extend "Keep a voice" to take a voice id, with a new name or an existing profile, and relabel every recording that holds the voice with page history.
- [x] 3.7 Add the owner operation `voice_prints.answer` with `not_now`, `ignore` and `forget`. Cap an ignored voice at `ignored_prints_max` prints, dropping the oldest and computing its centroid again. Test that it refuses a name and that no MCP tool enrols. Failure it catches: an agent names a stranger on the owner's behalf.
- [x] 3.8 Test with public or synthetic voices: one speaker in two recordings raises one item, two speakers raise none, a short cluster stores no print, an ignored voice raises nothing again, a print whose Source was deleted outside the removal path goes at the next sweep, and without the join values no print is stored and no item arises.

## 4. Speech terms

- [x] 4.1 Add the `speech-terms` registry with an empty core pack, the vault overlay, and its `schema_memory` subject.
- [x] 4.2 Carry the speech terms in one labelled `speech_terms` field on a `read_page` or `search_memory` result that returns a recording's transcript text: the leading whole terms within a character cap and the count left out. Carry the field once per search reply. Add none for an empty registry or a restricted caller. Give `unchecked` with no terms for an overlay that cannot be read or is invalid. Decoding receives no terms.
- [x] 4.3 On a real model, give an agent a transcript that mishears a listed name and one that says a real word that sounds like a listed term, each with and without the field. Failure it catches: the field never changes the name the agent writes, or it turns a real word into a listed term.
- [x] 4.4 Decide in one function which replies carry the terms, for page reads, searches and video windows, and call it from the read door on the engine's replies. A test against a live service compares both routes for a listed name and a broken list.
- [ ] 4.5 Put a short sign beside a recall's `recording_passage` when the vault lists terms, inside the recall's size limits, that names the read of its `read_ref`.

## 5. Person links and speaker lines

- [x] 5.1 Add `entity` to the profile, check the `person` trait when linking, keep the link through a rename, and drop it when the page goes.
- [x] 5.2 Filter the matched passage of a speaker-scoped `find` with a query to the speaker's lines, with each end from the next line's start or `unknown`. Match a linked page's title and aliases.
- [x] 5.3 Add the link to `enroll-speaker` and the terminal screen. Test a link to a page without the `person` trait. Failure it catches: a profile points at a company or a topic.

## 6. Restore estimate

- [x] 6.1 Keep the recent restores' throughput in a state file and load it on start. Test across a restart. Failure it catches: the first read after a restart says `unknown` although restores finished earlier.
- [x] 6.2 While a restore waits for its slot, estimate from the bytes that every holder of the hydration budget holds and the recent throughput, labelled as such, with `waited_seconds`.

## 7. Speech-stage defects

- [x] 7.1 On a CUDA out-of-memory error in any batched GPU stage, pin the job to sequential decoding and `detection_batch_cpu` and end the child with the new protocol status. On a second such exit of the same job, move an automatic job to the CPU, and keep a job on a pinned CUDA device waiting as for a busy GPU, with `gpu_wait` showing the out-of-memory reason. Keep the free GPU memory that the probe read before the failed attempt loaded its model, and start a child for the job only when the probe reads more than that plus `EVERMATTER_GPU_MIN_FREE_GB`. Reproduce on a GPU with a batch size above its memory, in the decode and in language detection. Failure it catches: the fallback crashes on a broken device context, an automatic job requeues without end, or a pinned job waits without a visible reason or retries into the same failure.
- [x] 7.2 Decode sequentially when the token check fails, and record `asr_decoding_reason: token-check`. Test with a tokenizer whose tokens differ. Failure it catches: a faster-whisper update makes the check raise and fails every batched transcription.

## 8. Proof and ship

- [x] 8.1 On a development machine with a GPU, process public recordings end to end through the real service with `EVERMATTER_DIARIZE` on: turns present, a far-field turn and an interjection named, a public enrolled profile matched, a second recording raising the item after the opt-in, and "Keep a voice" relabelling both. Where task 2.6 failed, check instead that no turn is matched and no item arises.
- [x] 8.2 Update the shipped media skill, the reference page and the generated files: the line splits, the opt-in, the review item, the speech terms and the restore wait. Add the user note.
- [ ] 8.3 Get the blind review of the finished change. The voice-print store, its opt-in and its deletion are reviewed as stored biometric data.
- [ ] 8.4 Release. On the personal server, check that a new recording made after the release gets turns with the owner named, and that a read of a recording's transcript carries `speech_terms` once the vault lists terms. Diarising earlier recordings again is the owner's separate decision.
- [ ] 8.5 Archive this change with `openspec archive`, with the strict gate before and after.
