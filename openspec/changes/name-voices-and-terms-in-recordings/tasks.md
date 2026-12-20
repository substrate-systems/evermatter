## 1. Replay the failing cases before building

- [ ] 1.1 Confirm that the restorative fix that makes the voice embedder load has merged, and build on its branch point. Do not repeat its readiness, `unavailable`, folding or no-turn changes.
- [ ] 1.2 Replay the two hard cases with today's code on public or synthetic audio: a far-field speaker matched against a profile enrolled from close speech, and a line that spans a short interjection by another speaker. Use a public multi-speaker corpus with headset and distant channels, or mix a far-field interjection into a public recording. Record the cluster scores, the turn scores and the labels. Failure it catches: the build fixes cases that do not reproduce, or misses the real ones.
- [ ] 1.3 Diagnose the restoring-wait complaint from the service's media log before building section 7: which case the answer was in (no throughput after a restart, or a wait for the slot) and what held the slot. If the cause is neither, return to the design (D12).

## 2. Matching

- [ ] 2.1 Move every speaker threshold into the speaker policy in `media_models.json` with a source line. Keep the `EVERMATTER_VOICE_*` overrides. Make a profile's stored threshold an override only.
- [ ] 2.2 Embed every cluster and turn of a recording in one model load and one decode of the audio.
- [ ] 2.3 Give a profile several centroids: match by the best centroid, and add a sample to the nearest centroid under `print_join` and `print_margin`, else as a new centroid. Migrate each single centroid, keep writing `centroid` as the centroid with the most samples, and refuse a write after a failed read of an existing store file. A missing file is an empty store. Failure it catches: a rollback to a retained release matches no profile, or a failed read wipes every profile.
- [ ] 2.4 Match each turn of an anonymous cluster above `min_turn_seconds` against every profile under `turn_threshold` and the margin. Test with task 1.2's far-field case. Failure it catches: a far-field voice stays anonymous, or a turn of another speaker takes the owner's name.
- [ ] 2.5 Split a line that overlaps another speaker's turn for at least `min_split_seconds`: by word timing where the engine returns it, else by decoding the parts as clips. Leave the line whole under the larger overlap when a part gives no text. Count both outcomes in the sidecar. Test with task 1.2's interjection. Failure it catches: an interjection inside a long line keeps the other speaker's label.
- [ ] 2.6 Calibrate on the AMI Meeting Corpus after checking its licence. Pick values on its train and dev meetings, and confirm them once on its held-out test meetings. Run with one enrolled profile and with several, including profiles that hold a headset and a distant centroid. Measure false joins and misses for prints, and wrong names and misses for clusters and turns, also among the other distant speakers. Set only the naming thresholds and the join pair by D4's lowest-value rule. If the test meetings name more wrong speakers than today's rule, keep today's values and leave the default unchanged. Record the result in the PR either way.

## 3. The diarisation default

- [ ] 3.1 Only after task 2.6 passes, make an unset or empty `EVERMATTER_DIARIZE` mean on where the sidecar is installed and the diarizer's device resolves to CUDA on a usable GPU. Resolve the device in one function that the diarizer's launch also uses, with `auto` resolving to CUDA only on a usable GPU. Keep the truthy and falsy values and the request's `diarize`. Test with the device setting unset, `cpu`, `cuda` and `auto`, in a bulk-GPU mode and another mode, with a usable and an unusable GPU, and without the sidecar. Failure it catches: the default diarises on a CPU, or a falsy value still diarises.
- [ ] 3.2 Let a supplied timed transcript win over the default and the operator's switch, and let only a request's `diarize: true` override it. Failure it catches: every recording with subtitles is transcribed again.
- [ ] 3.3 Build the sidecar in the installer and the upgrade only where the effective setting can diarise: the switch is truthy, or it is unset, the install profile includes diarisation and the diarizer's device resolves to a usable CUDA GPU. Make the readiness line and `doctor` evaluate the same rule at runtime and, when it holds and the active lock has no sidecar, warn with the build command. Test a lock change on each kind of host. Test an unset switch on a usable CUDA GPU with no sidecar, after the GPU becomes usable and after the owner sets a bulk-GPU mode or `EVERMATTER_DIARIZE_DEVICE=cuda`. Failure it catches: a host that can diarise keeps no sidecar or loses diarisation without a warning, or a host that cannot gets a multi-gigabyte stack.

## 4. Voice prints and recurring voices

- [ ] 4.1 Add `evermatter voice-prints on`, with the disclosure, a typed confirmation that refuses without a terminal and a recorded `consent_at`, and `off`, which deletes every print with counts. Failure it catches: an agent's one-line shell call turns prints on.
- [ ] 4.2 Add the voice-print store: SQLite with `secure_delete`, `rebuildable=True` in the registry, a `clear` entry keyed by Source ref in the state-file registry of `remove-saved-source`, and the sweep at each print write and worker start that deletes expired one-recording voices and every print whose Source ref no longer resolves. Store prints only while prints are on, never for a cluster whose named turns reach `named_share`, and otherwise from its unnamed turns when they hold at least `min_print_seconds`. Join prints by D4, never within one recording.
- [ ] 4.3 Delete a recording's prints at once when its Source is removed, through the removal path of `remove-saved-source`. This task waits for that change to merge; the rest of section 4 does not, and the sweep covers every other removal.
- [ ] 4.4 Replace a recording's prints when it is diarised again, carrying each voice by turn overlap.
- [ ] 4.5 Raise one `recurring_unknown_voice` item at `recurring_after` recordings, with sample lines, and show each recording only to a caller that can see it. Register the category where the audit registers categories.
- [ ] 4.6 Extend "Keep a voice" to take a voice id, with a new name or an existing profile, and relabel every recording that holds the voice with page history.
- [ ] 4.7 Add the owner operation `voice_prints.answer` with `not_now`, `ignore` and `forget`. Cap an ignored voice at `ignored_prints_max` prints, dropping the oldest and computing its centroid again. Test that it refuses a name and that no MCP tool enrols. Failure it catches: an agent names a stranger on the owner's behalf.
- [ ] 4.8 Test with public or synthetic voices: one speaker in two recordings raises one item, two speakers raise none, a short cluster stores no print, an ignored voice raises nothing again, and a print whose Source was deleted outside the removal path goes at the next sweep.

## 5. Speech terms

- [ ] 5.1 Add the `speech-terms` registry with an empty core pack, the vault overlay, and its `schema_memory` subject.
- [ ] 5.2 Pass the leading whole terms that fit the hint budget as `hotwords` on both faster-whisper paths. Record `asr_terms`, the counts used and dropped, and `asr_terms_fingerprint`. Record `unsupported-engine` on onnx-asr and mlx-whisper.
- [ ] 5.3 On public recordings, compare transcripts with and without the terms: one that says an uncommon proper noun, one in a language other than English, one that says a real word that sounds like a listed term, and two that never say the terms. Use a term list that fills the budget. Failure it catches: the hint has no effect, replaces a real word, or puts words into speech that never said them.

## 6. Person links and speaker lines

- [ ] 6.1 Add `entity` to the profile, check the `person` trait when linking, keep the link through a rename, and drop it when the page goes.
- [ ] 6.2 Filter the matched passage of a speaker-scoped `find` with a query to the speaker's lines, with each end from the next line's start or `unknown`. Match a linked page's title and aliases.
- [ ] 6.3 Add the link to `enroll-speaker` and the terminal screen. Test a link to a page without the `person` trait. Failure it catches: a profile points at a company or a topic.

## 7. Restore estimate

- [ ] 7.1 Keep the recent restores' throughput in a state file and load it on start. Test across a restart. Failure it catches: the first read after a restart says `unknown` although restores finished earlier.
- [ ] 7.2 While a restore waits for its slot, estimate from the bytes that every holder of the hydration budget holds and the recent throughput, labelled as such, with `waited_seconds`.

## 8. Speech-stage defects

- [ ] 8.1 On a CUDA out-of-memory error in any batched GPU stage, pin the job to sequential decoding and `detection_batch_cpu` and end the child with the new protocol status. On a second such exit of the same job, move an automatic job to the CPU, and defer a job on a pinned CUDA device under the busy-GPU back-off with `gpu_wait` showing the out-of-memory reason. Reproduce on a GPU with a batch size above its memory, in the decode and in language detection. Failure it catches: the fallback crashes on a broken device context, an automatic job requeues without end, or a pinned job waits without a visible reason.
- [ ] 8.2 Decode sequentially when the token check fails, and record `asr_decoding_reason: token-check`. Test with a tokenizer whose tokens differ. Failure it catches: a faster-whisper update makes the check raise and fails every batched transcription.

## 9. Proof and ship

- [ ] 9.1 On a development machine with a GPU, process public recordings end to end through the real service with the diarizer on a usable CUDA GPU and the switch unset: turns present, a far-field turn and an interjection named, a public enrolled profile matched, a second recording raising the item after the opt-in, and "Keep a voice" relabelling both.
- [ ] 9.2 Update the shipped media skill, the reference page and the generated files: the default by device, the opt-in, the review item, the speech terms and the restore wait. Add the user note, which also says that a host with the switch on stops transcribing and diarising recordings that arrive with matching subtitles unless a request asks for speaker labels.
- [ ] 9.3 Get the blind review of the finished change. The voice-print store, its opt-in and its deletion are reviewed as stored biometric data.
- [ ] 9.4 Release. On the personal server, check that a new recording made after the release gets turns with the owner named, and that `asr_terms` reads `applied` once the vault lists terms. Diarising earlier recordings again is the owner's separate decision.
- [ ] 9.5 Archive this change with `openspec archive`, with the strict gate before and after.
