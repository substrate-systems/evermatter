## Why

A person records a meeting, a class or a dictation and wants to know who said what, and to read names spelled right. With diarisation on, three causes still leave a known voice unnamed:

1. A release environment whose torchaudio build does not match torch's CUDA build cannot import the voice embedder. Every cluster then stays anonymous, and nothing is compared. A separate restorative fix covers this (Dependencies).
2. Far-field speech, such as a person who speaks from across a room, scores below the matching floor against a profile enrolled from close speech. Diarisation can also split that voice across clusters, so no cluster carries enough of it.
3. A transcript line can span a speaker change. The whole line goes to the speaker with the larger overlap, so a short interjection inside a long line carries the other speaker's label.

Other gaps remain on a working stack:

4. A profile holds one centroid. Samples from different microphones fold into one average that fits none of them.
5. An unknown voice is `Speaker A` in every recording. Nothing notices that the same unknown person spoke in five recordings.
6. A voice profile is a free-text name, not linked to a person page. A search by speaker returns whole pages, not the person's lines.
7. Proper nouns that the speech model does not know come out misspelled. An agent then reads the wrong word and can save a wrong conclusion.
8. The first read of an evicted recording after a restart answers `MEDIA_RESTORING` with the estimate `unknown`, and a restore that waits for its slot gives no estimate at all.
9. Two speech-stage defects were deferred to this batch. A CUDA out-of-memory error leaves the device unusable for the in-process fallback. A faster-whisper release that changes its tokens makes the token check raise, which fails every batched transcription.

## What Changes

- Speaker assignment works below the line: a line that spans a speaker change is split at the turn boundary. Turns of a cluster that matches no profile are matched one by one, so far-field speech can be named turn by turn.
- A profile can own several centroids, one for each microphone or condition. Matching scores each profile by its best centroid.
- Every speaker threshold moves into one data record, the speaker policy in `media_models.json`. The existing environment overrides keep their precedence. A new naming rule never runs on a guessed value. Per-turn matching, the centroid join and the print join stay off in this change, and today's cluster rule alone names speakers. A later change adds values by the conditions in design D4, which ask for a shown gain.
- Every cluster of a recording is embedded in one model load and one decode of the audio.
- The owner can opt in, at a terminal and after a disclosure, to keeping voice prints of unknown voices. A voice heard in enough recordings raises one review item. The owner names it through the existing "Keep a voice" action, as a new person or as an existing profile. An agent may relay only "not now", "ignore this voice" and "forget this voice". Until the print join has values, no print is stored, and `voice-prints on` says that recurring voices wait for calibrated values.
- A voice profile can link to a person page. A speaker-scoped search filters the passage that it returns to that speaker's lines.
- A vault holds its speech terms in a registry. A page read, a search or a video window read that returns a recording's words carries them in one short labelled field, so the agent can resolve a misheard name to the listed term. A recall that quotes a recording does not carry them yet. Decoding does not use them, because a decode hint can make the decoder drop speech.
- The throughput of finished restores survives a restart. A restore that waits for its slot gets an estimate from the bytes that every holder of the hydration budget holds, labelled as such.
- A CUDA out-of-memory error ends the media child with its own exit status and pins the job to unbatched stages, so the next child runs from a fresh context. A second such exit moves an automatic job to the CPU. On an explicitly pinned CUDA device the job waits as for a busy GPU, with the out-of-memory reason, until the GPU has more free memory, by a set floor, than it had before the failed attempt loaded its model. A failed token check falls back to sequential decoding and records why.

## What stays the same

- Diarisation stays behind the operator switch `EVERMATTER_DIARIZE`, and the sidecar build stays as today. A host that sets the switch keeps diarising every recording.
- Cloud cells do not diarise and keep no voice prints.
- Enrolment stays the owner's own act at a terminal. No agent tool enrols a voice or answers a naming item with a name.
- Profile matching alone is never human verification. Attribution still prefers an anonymous turn over a wrong name.
- Recordings that are already filed keep their text. Diarising them again is the owner's separate decision.
- Speech decoding and stored transcripts do not change with the speech terms.

## Deferred

- Default-on diarisation for hosts without the operator switch: deferred to its own change, which needs one settings resolver shared by install, upgrade, readiness and launch.
- A word stored twice at a window boundary stays deferred. The batched options carry no word timestamps, so the stage cannot detect a repeated word, and no detection rule is defined.
- Speech that the model skips inside a window that it closed stays deferred. The model gives no sign of such a gap. Finding one needs a comparison with voice-activity spans and its own false-mark measurement.

## Dependencies

- The restorative fix that makes the voice embedder load (branch `fix/voice-embedder-loads`). It brings a readiness check that imports the embedder, an `unavailable` attribution fact when the embedder fails, normalised folding of profile samples, and no speaker label on a line that overlaps no turn. This change builds on it and repeats none of it.
- `remove-saved-source`, for the state-file registry that names how removal clears the voice-print store.
- `keep-speech-results-in-cloud`, for the "Keep a voice" action that this change extends.

## Capabilities

### Modified Capabilities

- `speaker-diarization`: line splitting, per-turn matching, several centroids per profile, thresholds as data, opt-in voice prints and recurring voices, person links, and the speaker's lines in a search.
- `automatic-media-processing`: speech terms beside transcript reads, the out-of-memory exit and the token-check fallback.
- `video-frames`: the restore estimate survives a restart and covers a restore that waits for its slot.

## Impact

- Code: `extract.py` (one-load embedding, line splitting, decode options, the out-of-memory exit, `_resuming_pipeline`), `speaker_assignment.py`, `speaker_attribution.py`, `voice_profiles.py`, a new voice-print store, `speaker_names.py`, `find_parts.py`, the audit and the review queue, `media_worker.py` (a new exit status), `media_restore.py`, a new registry pack `speech-terms.yaml` with `speech_terms.py` and the replies of `read_page`, `search_memory` and the video window read, also through the read door, `media_models.json`, the shipped media skill and its generated files.
- Hosts: a host that sets `EVERMATTER_DIARIZE` keeps diarising every new recording, now with line splits. Every other host diarises as today; the speech terms field, the out-of-memory exit and the restore estimate reach every host.
- Privacy: voice prints of people other than the owner are biometric data. They exist only after the owner's opt-in. They stay in the account's private state, out of pages, the search index and backups. A voice heard in one recording only expires. A sweep at each print write and at each worker start deletes expired voices and every print whose Source no longer resolves, and the sweep deletes the prints of a removed Source; the removal itself does so once `remove-saved-source` has shipped.
- Stored data: each existing profile's single centroid becomes its first centroid. The store keeps writing `centroid` as the primary centroid and `samples` as its count, so a rollback to a retained release still matches and folds samples with the right weight. An enrolment made on an older release drops the extra centroids and the person link. The voice-print store and the throughput file are new state files.
