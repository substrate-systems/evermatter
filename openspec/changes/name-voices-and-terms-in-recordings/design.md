## Context

Diarisation, profile matching and speaker search already exist (`speaker-diarization`). They run after speech decoding, so they work with every engine. They are off unless the operator sets `EVERMATTER_DIARIZE`, and an unmatched voice is anonymous per recording. Profiles live in one local JSON store keyed by a free-text name, beside the embedding sidecar.

faster-whisper 1.2.1, the version the personal service runs, accepts `hotwords` in both the batched and the sequential pipeline. It truncates hint tokens to just under half of the decoder context. The ONNX decoder has fixed prompt tokens. mlx-whisper reads `initial_prompt`; this change does not use it (Non-Goals).

`MEDIA_RESTORING` already carries an estimate from this restore's rate or the rate of recent restores in this process (`video-frames`, "The Restoring Answer Carries An Estimate"). After a restart, neither exists until a restore has moved bytes for a second, so the first answer reads `unknown`.

## Goals / Non-Goals

**Goals:**
- Every recording on a personal server with the sidecar gets speaker turns, with the owner and other enrolled people named where the matching rules allow.
- The person names a recurring unknown voice once, and only when it recurs.
- A person's lines can be found across recordings.
- Proper nouns that the vault lists are spelled right more often, with no new invented words in recordings that do not say them.
- The first restore after a restart gives an estimate, and a restore that waits for its slot says how long it has waited.

**Non-Goals:**
- Diarisation on Cloud cells.
- An agent tool that enrols a voice or creates a voice print from a sample that the person did not confirm.
- Running the new behaviour over recordings that are already filed. That is the person's separate decision; the existing re-diarize back-fill stays the tool for it.
- Speech terms on the ONNX and mlx-whisper engines.
- Estonian word merging. It is low priority, and the person finds it intelligible.

## Decisions

### D1. On by default where the sidecar is installed

Diarisation runs when the sidecar is installed and the request does not say `diarize: false`. `EVERMATTER_DIARIZE` keeps its meaning as an operator switch, with one change: unset now means "on if installed". A falsy value (`""`, `0`, `false`, `no`, `off`) still turns it off. Installing the sidecar stays the install profile's choice, so a host without it behaves as today.

With zero enrolled profiles, the output stays the anonymous diarisation of today.

Why not a vault setting: the cost falls on the host, and the host's operator already has the switch. A per-request `diarize` already covers one recording.

### D2. Unmatched voices become local voice prints

After matching, each cluster that no profile claims is stored as a voice print: its 192-dimension centroid, the Source ref, the cluster's label, its total speech seconds and up to three sample line spans. The store is a new state file beside `.voice_profiles.json`, registered in the registry of state files, never under vault pages and never indexed.

A cluster with less speech than the policy's `min_print_seconds` is not stored: a short cluster gives a poor centroid and a false recurrence.

When a new print matches an earlier one under the same cosine rules that match a profile (threshold, margin, relative gap), the two join one unknown voice. The rules and `min_print_seconds` live in `media_models.json` under the speaker policy, beside the existing thresholds. They are not new constants in code.

### D3. Ask only when a voice recurs

When an unknown voice is heard in at least `recurring_after` recordings (policy data, default 2), the audit raises one finding of the category `recurring_unknown_voice`. It names the recordings and quotes the sample lines with their times. The finding reaches the person through the existing review queue.

Three answers exist:

- **A name.** The service enrols a profile from the voice's prints (the mean of their centroids, weighted by speech seconds), optionally linked to a person page (D4). It relabels every recording that holds the voice through the existing speaker-name path, which writes page history. The prints become profile samples and leave the print store.
- **Not now.** The finding stays dismissed until the voice reaches one more recording.
- **Forget this voice.** The prints are deleted, and the voice is not raised again. A later recording of the same person starts a new unknown voice.

Why the review queue: it already carries findings that need the person's decision, it survives restarts, and an agent can show it and relay the answer. The audit's category list is a tuple in code today (old debt, reported, not changed here). This change adds its category where the audit registers categories.

The answer is the person's own act, so enrolment stays an owner action. An agent can relay it but cannot answer for the person.

### D4. A profile can link to a person page

A profile MAY carry `entity`, the ref of a page whose type has the `person` trait. The service checks the ref when it links. When the linked page is renamed, the profile follows the ref. When it is removed, the link is dropped, and the profile keeps its name.

A recording's `speakers:` list keeps profile names, so the existing filter still works. When a profile has a link, the filter also matches the linked page's title and aliases.

### D5. A search by speaker returns the speaker's lines

`find` with `speakers` and a query returns, for each matching page, the lines of that speaker that match the query, each with its start and end time. With `speakers` and no query, it returns the speaker's first lines up to the reply's line limit and says how many more there are. The lines come from the stored speaker turns (`speaker_names.lines_of`), not from a new index.

Why no new index: speaker turns are already in the transcript text with their labels. A recording holds tens of turns per speaker, and the page set is already narrowed by the `speakers:` filter.

### D6. Speech terms are vault data

A new registry, `speech-terms`, ships empty in the core pack and reads the vault overlay `_Schema/speech-terms.yaml`. Each entry is a term as it is spelled, with optional spoken variants. The person or an agent adds a term through `schema_memory` with the subject `speech-terms`, by the same propose and save steps as the other registries.

On faster-whisper, the stage passes the terms as `hotwords`, joined in registry order. When they exceed the engine's hint budget, the stage keeps the terms in order and records how many it dropped. The sidecar records `asr_terms: applied | none | unsupported-engine` and the number of terms used. ONNX and mlx-whisper record `unsupported-engine`.

Why `hotwords` and not `initial_prompt`: the batched pipeline carries `hotwords` into every window, and a prompt reads as preceding text, which the model can copy into silence. The risk is the same in kind for both, so task 3.3 measures it.

The list is per vault and never in code. The names in a person's vault are private and do not appear in fixtures or tests; tests use invented terms.

### D7. Restore throughput survives a restart

When a restore finishes, the service appends its bytes and seconds to a small state file, which keeps the last `RECENT_RESTORES` entries. On start, it loads them as the recent-restores throughput. The estimate's basis then reads `recent restores` on the first read after a restart.

While a restore waits for the hydration slot, the answer keeps the estimate `unknown`, adds `waited_seconds` and `queue_position`, and says that the restore waits behind others. Elapsed time and position are facts, not guesses, so they are never 0 when unknown: a missing value is `unknown`.

### D8. The three deferred defects

- **Out of memory.** After a real CUDA out-of-memory error, the device context in that process cannot be trusted. The stage ends the job's worker and requeues the job once with `asr_decoding: sequential` pinned. The next worker decodes sequentially from a fresh context. The worker is already disposable per job, so this adds no new process model. A second out-of-memory error fails the job with a reason that names the card's memory.
- **A word stored twice.** When two consecutive windows both hold a word whose timestamps overlap the boundary, the merge keeps the one occurrence with the earlier end. A test reproduces the overlap with a recorded window pair.
- **Changed tokens.** When the token check in `_resuming_pipeline` does not hold, the stage decodes without resumption and records `asr_resume: unavailable`. It does not fail the transcription.

## Risks / Trade-offs

- **Default-on cost on CPU.** A three-hour recording adds a long pyannote pass on a CPU-only host. Mitigation: the switch stays, and task 6.2 measures the cost on one CPU host and one GPU host. If the CPU cost is out of proportion, the default stays on only where a GPU is healthy. That is a design change, made with the measurement, not guessed now.
- **False recurrence.** Two different people with similar voices can join one unknown voice. Mitigation: the joining rules are those of profile matching, the review item quotes lines from each recording so that the person can see the mix-up, and "Forget this voice" exists.
- **Hint words invented in silence.** A recording that never says a term can gain it. Task 3.3 checks recordings without the terms, and the stage records which terms it applied, so a reader can judge a suspect word.
- **Voice prints of other people.** They are biometric data. They stay on the personal server, are not indexed, are deleted with "Forget this voice", and go with the removal of their last recording (`remove-saved-source` follows the Source ref).

## Migration

None for pages. The two new state files start empty. Existing profiles gain an empty `entity`.

## Open Questions

None that block the build. The CPU-default question is answered by task 6.2's measurement (Risks).
