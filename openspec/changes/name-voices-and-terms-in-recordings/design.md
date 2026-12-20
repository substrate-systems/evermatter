## Context

Diarisation, profile matching and speaker search exist (`speaker-diarization`). They run after speech decoding, so they work with every engine. Matching embeds each cluster with ECAPA, decoding the audio once per cluster, and compares the cluster mean with one centroid per profile. The thresholds are code constants, some with environment overrides. Each transcript line takes the label of the turn that it overlaps most.

Diarisation is off unless the operator sets `EVERMATTER_DIARIZE`. The diarizer's device follows the compute mode: the GPU in performance mode, else the CPU. The `diarization-cpu-sidecar` change measured both paths; this change reuses that measurement and runs none of its own.

The restorative fix named in the proposal makes the embedder load, reports `unavailable` when it cannot, and folds normalised samples. With it, close-microphone speech matches a close-microphone profile. Two hard cases remain: far-field speech and a line that spans a speaker change.

faster-whisper 1.2.1 accepts `hotwords` in the batched and the sequential pipeline. It cuts hint tokens at a token count, not at a word, and the hint shares the decoder's context with the text it decodes.

`MEDIA_RESTORING` carries an estimate from this restore's rate or the rate of recent restores in this process (`video-frames`). Hydration is a cross-process budget of bytes and slots in SQLite. Waiters poll it with back-off, so there is no queue and no position.

## Goals / Non-Goals

**Goals:**
- A known voice is named in far-field recordings and inside lines that span a speaker change, with no more wrong names than today.
- Every recording on a GPU host in performance mode gets speaker turns without a request.
- The owner names a recurring unknown voice once, and only after opting in to voice prints.
- A person's lines can be found across recordings.
- Proper nouns that the vault lists are spelled right more often, with no new invented words.
- The first restore after a restart, and a restore that waits for its slot, give a labelled estimate.

**Non-Goals:**
- Diarisation on Cloud cells.
- An agent tool that enrols a voice, names a recurring voice or turns voice prints on.
- Diarising recordings that are already filed. The re-diarize back-fill stays the tool for that, at the owner's decision.
- Speech terms on the ONNX and mlx-whisper engines.
- Word timestamps in decoding, and the two speech-stage defects listed under Deferred.

## Decisions

### D1. A line that spans a speaker change is split

A line is split when it overlaps the turns of another speaker for at least the policy's `min_split_seconds`. Where the engine returns word timings, each word goes to the turn that holds its midpoint, and the line splits where the speaker changes. No configured engine returns them today, and this change does not turn them on (Deferred). Otherwise the stage cuts the line's audio at each turn boundary and decodes each part again as a clip, in the line's language. This uses the clip decoding that the declared-language path already runs.

A part that gives no text, or an engine that cannot decode a clip, leaves the line whole under the speaker with the larger overlap. The sidecar counts the lines split and the lines left whole.

Why not split the text in proportion to time: that guesses which words a speaker said and can put words in the wrong mouth, which the never-mis-name rule forbids. Cost: one short decode per crossing line, bounded by the number of crossings.

### D2. Turns of an anonymous cluster are matched one by one

The cluster mean is matched first, as today. A cluster that stays anonymous has each of its turns of at least `min_turn_seconds` embedded and matched. A turn takes a profile's name when it clears `turn_threshold` and beats every other profile by `margin`. A far-field voice that diarisation split across clusters is then named turn by turn, without merging the clusters.

A cluster that has any named turn stores no voice print (D7), so the owner's far-field voice never becomes a stranger to name.

### D3. A profile owns several centroids

A profile holds one or more centroids, each with its sample count. A profile's score for a cluster or a turn is its best centroid's cosine. The margin and standout rules compare profiles by these scores.

A new sample joins the profile's nearest centroid when it clears `print_join` and beats the runner-up by `print_margin`. Otherwise it becomes a new centroid of the profile. Each centroid comes from an owner's act, so the count grows only with those acts, and no cap is needed.

### D4. Thresholds are one data record

Every speaker threshold moves into the speaker policy in `media_models.json`: the floor, margin, confident delta, relative gap, merge threshold, `turn_threshold`, `min_turn_seconds`, `min_split_seconds`, `print_join`, `print_margin`, `min_print_seconds`, `recurring_after` and `single_recording_days`. The record carries a source line for its values. The existing `EVERMATTER_VOICE_*` overrides keep their precedence. A profile's stored threshold becomes an owner override only.

A print joins a voice's centroid, not another print, with a margin over the runner-up, as face groups do. Single linkage between prints would chain different people together.

Calibration runs on a public corpus whose speakers recur across sessions on different microphones, such as the AMI Meeting Corpus, with its headset and distant channels. It measures false joins and misses for prints, and wrong names and misses for turns. Each value is the lowest that names no more wrong speakers on the corpus than today's cluster rule. The default changes (D6) only after this calibration.

### D5. One model load per recording

The stage decodes the audio once and loads the voice-embedding model once per recording, for every cluster and turn that it embeds. Today's per-cluster decode was accepted only while diarisation was opt-in.

### D6. The default follows the compute mode

With `EVERMATTER_DIARIZE` unset, diarisation runs when the sidecar is installed and the compute mode is performance, where the diarizer uses the GPU. In every other mode, unset means off. A truthy value turns it on in any mode, and a falsy value turns it off. A request's `diarize` wins over both.

Why per mode: on the CPU the diarizer holds the single media worker for a large share of each recording's length, which delays every other media job. On the GPU the hold is short. The rule is fixed now, from the earlier measurement, not after a new one.

A supplied timed transcript wins over the default and over the operator's switch. Only a request's `diarize: true` makes the recording transcribed and diarised instead. The operator's switch is a host-wide setting, not a statement about one recording.

The installer and the upgrade build the sidecar for each release whose install profile includes the diarization extra, whatever the switch says. A lock change then always builds the new sidecar, and an operator who turns diarisation on later needs no rebuild.

### D7. Voice prints are the owner's opt-in

The owner turns prints on with `evermatter voice-prints on`, at a terminal. The command shows a disclosure and asks for a typed confirmation, as `evermatter faces on` does. The disclosure says what is stored, where, how long, how it is deleted, and that the other people's consent is not the owner's to give. The command refuses without a terminal, and no flag takes the confirmation. `evermatter voice-prints off` stops new prints and deletes every stored print, with counts. A print has no use while prints are off, and the store holds only strangers' templates.

While prints are on, each cluster that no profile claims, with no named turn and at least `min_print_seconds` of speech, is stored as a print. A print holds its centroid, the Source ref, the cluster's turn spans and up to three sample line spans. It joins a voice by D4 and never joins a voice that already holds a print of the same recording.

The store is a SQLite database in the account's private state directory with `PRAGMA secure_delete=ON`. Its registry family declares `rebuildable=True`, so backups leave it out. Its entry in the state-file registry of `remove-saved-source` is `clear`, keyed by Source ref. Removing a recording's Source deletes that recording's prints. A voice whose prints are all from one recording expires after `single_recording_days` (default 90, which covers a monthly series). Each print write and each worker start delete expired voices.

When a recording is diarised again, its old prints are replaced. A new print keeps the voice of the old print whose turns cover more than half of its speech, as `speaker_names.carry` carries names. Otherwise it joins by D4.

### D8. Recurring voices and their answers

When a voice holds prints of at least `recurring_after` recordings (default 2), the audit raises one `recurring_unknown_voice` item. It carries the voice id and quotes sample lines with their times. A caller sees a recording in the item only when it can see that recording's page. A recording it cannot see reads as absent, and an item that falls below `recurring_after` for that caller is not raised for it.

The item points to the existing "Keep a voice" action, which gains a voice id: `evermatter enroll-speaker --voice <id>` and the terminal Home's screen. The owner gives a new name, which enrols a profile from the voice's prints, or an existing profile, whose centroids the voice's centroid joins by D3. Each recording that holds the voice is relabelled through the speaker-name path, with page history, and the prints leave the store. Enrolment stays off the MCP surface.

An agent may relay three answers through one owner operation, `voice_prints.answer`, on MCP, the CLI and REST:

- **Not now.** It writes the review queue's dismissal with reason `deferred`. The item returns when the voice reaches one more recording, as a new signal version.
- **Ignore this voice.** The voice keeps its prints with the state `ignored`. Later prints that join it are stored under D7's rules, and no item is raised for it again.
- **Forget this voice.** Its prints are deleted. A later recording of the same person starts a new voice.

### D9. A profile can link to a person page

A profile MAY carry `entity`, the ref of a page whose type has the `person` trait. The service checks the trait when it links. A renamed page keeps the link through its ref; a removed page drops it, and the profile keeps its name. A speaker filter also matches the linked page's title and aliases.

### D10. A speaker-scoped search filters its passage

`find` already returns, for each hit, the passage that matched. With `speakers` and a query, that passage is filtered to the requested speaker's lines. Each line carries its start and its end. The end is the start of the next line; the last line's end, and the times of merged turns, read `unknown`. A hit whose passage holds none of the speaker's lines says so. Without a query, results are unchanged. A no-query listing of a speaker's lines would be a new read over every timed line.

### D11. Speech terms are vault data

A new registry, `speech-terms`, ships empty in the core pack and reads the vault overlay `_Schema/speech-terms.yaml`. Each entry is a term as it is spelled. The person or an agent adds one through `schema_memory` with the subject `speech-terms`.

On faster-whisper, the stage passes the terms as `hotwords` in registry order. It keeps the leading whole terms whose tokens fit the hint budget, which it computes from the engine's tokenizer and decode budget, so the library never cuts a term in half. The sidecar records `asr_terms` (`applied`, `none` or `unsupported-engine`), the counts used and dropped, and `asr_terms_fingerprint`, a hash of the applied terms. A reader can then tell which list decoded a recording.

Why `hotwords` and not `initial_prompt`: the batched pipeline carries `hotwords` into every window, and a prompt reads as preceding text, which the model can copy into silence. The terms in a person's vault are private, so fixtures and tests use invented or public terms.

### D12. The restore estimate survives a restart and covers the wait

When a restore finishes, the service appends its bytes and seconds to a small state file that keeps the last `RECENT_RESTORES` entries. On start, it loads them as the recent throughput.

While a restore waits for its slot, the estimate comes from the bytes that the running restores hold in the hydration budget, plus this restore's bytes, at the recent throughput. Its basis reads `bytes ahead and recent restores`. The answer says that another waiting restore may take the slot first, because waiters poll and there is no queue. The answer also carries `waited_seconds`. With no stored throughput, the estimate reads `unknown`.

### D13. The speech-stage defects

- **Out of memory.** A CUDA out-of-memory error in the batched decode or in batched language detection ends the media child with a new exit status of the parent-child protocol. Before it exits, the child pins `asr_decoding: sequential` on the job in the job store, as each protocol status decides its own job's fate. No attempt is counted. The next child decodes sequentially from a fresh device context. If that decode also runs out of memory, today's rule applies: an explicit CUDA request defers as for a busy GPU, and automatic mode moves the job to the CPU.
- **Token check.** When the tokens fail the check that reading on needs, the stage decodes the file sequentially, as the plain batched pipeline would drop the rest of each open window. The sidecar records `asr_decoding: sequential` with `asr_decoding_reason: token-check`. The out-of-memory path records `out-of-memory` in the same field.

## Deferred

- **A word stored twice.** The batched options carry no word timestamps, so the stage cannot see a word repeated at a boundary, and no detection rule is defined. Turning on word timestamps changes the batched path and its window resumption, which needs its own measurement.
- **Gaps inside a closed window.** The model gives no sign of speech that it skipped inside a window that it closed. Finding such a gap needs a comparison with voice-activity spans and a measurement of false marks.

## Scale

- Default-on runs only where the diarizer uses the GPU, so the CPU worker hold of a long recording does not grow.
- One decode and one model load per recording replace one decode per cluster. Turn embeddings run only for anonymous clusters and turns above `min_turn_seconds`.
- A line split decodes one short clip per crossing line.
- A print join is one product with the voice centroid matrix. Retention and removal bound the number of voices.
- Speaker lines filter a passage that `find` already computed. No new index or read is added.
- The waiting estimate reads the budget's holders, a handful of rows.

## Risks / Trade-offs

- **Per-turn wrong names.** A short turn gives a noisy embedding. Mitigation: `min_turn_seconds`, the margin, and a calibration that admits no more wrong names than today's rule.
- **Clip decoding changes a line's words.** A part decoded alone loses its context. Mitigation: only crossing lines are split, a part without text leaves the line whole, and the sidecar counts both outcomes.
- **False recurrence.** Two similar voices can join one voice. Mitigation: the centroid join with a margin, no join within one recording, the item's sample lines from each recording, and "forget this voice".
- **Voice prints of other people.** Mitigation: the owner's opt-in after a disclosure, no backups, retention, deletion with the recording, and `off` deletes everything.
- **Hint words invented in silence.** Task 5.3 checks recordings that never say the terms, and the fingerprint names the list that decoded each recording.

## Migration

- Each existing profile's single centroid becomes its first centroid, with its sample count. A stored threshold equal to the former code default is dropped, so the calibrated floor applies. Any other stored value stays as the owner's override.
- A profile write that follows a failed read of the store refuses, so the migration cannot overwrite the store with a partial copy.
- The voice-print store and the throughput file start empty. No page is migrated.

## Open Questions

None that block the build.
