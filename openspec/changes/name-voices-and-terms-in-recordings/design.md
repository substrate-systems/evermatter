## Context

Diarisation, profile matching and speaker search exist (`speaker-diarization`). They run after speech decoding, so they work with every engine. Matching embeds each cluster with ECAPA, decoding the audio once per cluster, and compares the cluster mean with one centroid per profile. The thresholds are code constants, some with environment overrides. Each transcript line takes the label of the turn that it overlaps most.

Diarisation is off unless the operator sets `EVERMATTER_DIARIZE`, and the upgrade builds the diarization sidecar when that switch is on. This change keeps both.

The restorative fix named in the proposal makes the embedder load, reports `unavailable` when it cannot, and folds normalised samples. With it, close-microphone speech matches a close-microphone profile. Two hard cases remain: far-field speech and a line that spans a speaker change.

An agent reads a transcript through `read_page`, which returns the recording's page with the transcript as its body, and `search_memory`, whose hit on a recording carries its media type and an excerpt or passage of the transcript. A video window read gives the words beside the pictures, and `recall_context` can quote a few lines on a lead. A passage-level search returns spans without text, so its reader opens the page.

`MEDIA_RESTORING` carries an estimate from this restore's rate or the rate of recent restores in this process (`video-frames`). Hydration is a cross-process budget of bytes and slots in SQLite. Waiters poll it with back-off, so there is no queue and no position.

## Goals / Non-Goals

**Goals:**
- A known voice is named inside lines that span a speaker change, with no more wrong names than today. Naming more far-field speech is prepared (D2) and stays off (D4).
- A new naming rule never runs on a guessed value.
- The owner names a recurring unknown voice once, and only after opting in to voice prints.
- A person's lines can be found across recordings.
- An agent that reads a transcript can resolve a misheard name to the term that the vault lists, and no decode loses speech for it.
- The first restore after a restart, and a restore that waits for its slot, give a labelled estimate.

**Non-Goals:**
- Diarisation on Cloud cells.
- Default-on diarisation for hosts without the operator switch (Deferred).
- An agent tool that enrols a voice, names a recurring voice or turns voice prints on.
- Diarising recordings that are already filed. The re-diarize back-fill stays the tool for that, at the owner's decision.
- Speech terms in decoding, or a rewrite of stored transcripts with them.
- Word timestamps in decoding, and the two speech-stage defects listed under Deferred.

## Decisions

### D1. A line that spans a speaker change is split

A line is split when it overlaps the turns of another speaker for at least the policy's `min_split_seconds`. Where the engine returns word timings, each word goes to the turn that holds its midpoint, and the line splits where the speaker changes. No configured engine returns them today, and this change does not turn them on (Deferred). Otherwise the stage cuts the line's audio at each turn boundary and decodes each part again as a clip, in the line's language. This uses the clip decoding that the declared-language path already runs. Each part lasts at least `min_split_seconds`. A shorter piece joins its longer neighbour, because the engine answers a fraction of a second with a stock phrase that nobody said. The engine can also stop short of a part's end and read on from there. Its text for a rest shorter than `min_split_seconds` is left out for the same reason.

A part that gives no text, or an engine that cannot decode a clip, leaves the line whole under the speaker with the larger overlap. The sidecar counts the lines split and the lines left whole. A line left whole keeps every word that it had, and loses only the second speaker's name.

**No word goes with a split.** A second decode can miss a word that the line has: at a part's edge, inside a part, or in a rest that is left out. So the stage compares the parts with the line that they replace, without case and punctuation, and character by character in a script without spaces. When the parts together say less than the line at some place, the line stays whole. A word that they give as another word is no loss, because either reading can be the right one. Some good splits are given up for this, because a kept word counts for more than a second speaker's name. Two other rules were rejected. To leave a line whole for any text in a short last rest gives up a good split for each made-up phrase. To compare nothing lets a split drop a word that the line had.

Why not split the text in proportion to time: that guesses which words a speaker said and can put words in the wrong mouth, which the never-mis-name rule forbids. Cost: one short decode per crossing line, bounded by the number of crossings.

### D2. Turns of an anonymous cluster are matched one by one

The cluster mean is matched first, as today. A cluster that stays anonymous has each of its turns of at least `min_turn_seconds` embedded and matched. A turn takes a profile's name when it clears `turn_threshold` and beats every other profile by `margin`. A far-field voice that diarisation split across clusters is then named turn by turn, without merging the clusters. It goes on only when a run has shown what it adds (D4). Per-turn matching stays off while the speaker policy lacks `turn_threshold` or `min_turn_seconds` (D4); today's cluster rule alone then names speakers.

When the named turns of a cluster hold at least the policy's `named_share` of its speech, the cluster stores no voice print (D7). The owner's far-field voice then does not become a stranger to name. A cluster below that share stores a print computed from its unnamed turns only.

### D3. A profile owns several centroids

A profile holds one or more centroids, each with its sample count. A profile's score for a cluster or a turn is its best centroid's cosine. The margin and standout rules compare profiles by these scores.

A new sample joins the profile's nearest centroid when it clears `print_join` and beats the runner-up by `print_margin`. Otherwise it becomes a new centroid of the profile. Each centroid comes from an owner's act, so the count grows only with those acts, and no cap is needed. This join stays off while the speaker policy lacks `print_join` or `print_margin` (D4): a new sample then folds into the primary centroid as today, so each profile keeps one centroid.

The store keeps writing `centroid`, set to the centroid with the most samples, and `samples`, set to that centroid's count, beside `centroids`. A rollback to a retained release then still matches each profile by that centroid and folds a new sample into it with the right weight. An enrolment made on an older release rewrites the profile with `centroid` and `samples` only, so it drops the extra centroids and the person link.

### D4. Thresholds are one data record

Every speaker threshold moves into the speaker policy in `media_models.json`: the floor, margin, confident delta, relative gap, merge threshold, `turn_threshold`, `min_turn_seconds`, `min_split_seconds`, `named_share`, `print_join`, `print_margin`, `min_print_seconds`, `recurring_after`, `single_recording_days` and `ignored_prints_max`. The record carries a source line for its values. The existing `EVERMATTER_VOICE_*` overrides keep their precedence. A profile's stored threshold becomes an owner override only.

A print joins a voice's centroid, not another print, with a margin over the runner-up, as face groups do. Single linkage between prints would chain different people together.

Calibration runs on the AMI Meeting Corpus, whose meeting series repeat the same speakers on headset and distant channels. Values are picked on its train and dev meetings and confirmed once on its held-out test meetings. The run covers one enrolled profile and several. It includes profiles that hold a headset centroid and a distant centroid, and it counts wrong names among the other distant speakers.

The record starts with today's values for the floor, margin, confident delta, relative gap and merge threshold. It holds no `turn_threshold`, `min_turn_seconds`, `print_join` or `print_margin`, because this change ships no measured value. Per-turn matching (D2), the centroid join (D3) and the print join (D7) stay off while their values are absent, so a new naming rule never runs on a guessed value. `min_split_seconds`, `min_print_seconds`, `named_share`, `recurring_after`, `single_recording_days` and `ignored_prints_max` are product choices that the record states with their reasons. They name nobody, and calibration does not set them.

The calibration picks `turn_threshold`, `print_join` and `print_margin` as the lowest values that name no more wrong speakers on the train and dev meetings than today's cluster rule, with false joins counted as wrong names. `min_turn_seconds` is the shortest turn that keeps that rate. The same rule may lower the floor, margin, confident delta and relative gap. Task 2.6 writes these values only when the held-out test meetings confirm that rate. If they name more wrong speakers than today's rule, the new values stay absent, today's values stay, and the PR records the result either way.

**State of the calibration.** It has run once, so its held-out test meetings are used up: another choice of values needs new ones, and nobody repeats this run. Its results are measurements and stay outside this repository. This change rests on none of them and holds no value.

The rule above has a mistake: it asks for no more wrong names, and it does not ask for a gain. A rule that names nobody passes it. So each naming rule goes on only when a run has shown what it adds. A later change adds the join values when all of this holds:

- `remove-saved-source` has shipped, so a removal deletes prints at once (D7).
- The change has its own full review, and the owner agrees to switch it on.
- It is settled how much of the measured result this public repository may show.
- Several centroids for each profile (D3) have been compared with one folded average, because the join values switch on D3 and the voice prints together.

`turn_threshold` and `min_turn_seconds` need more: a run on new far-field recordings in which per-turn matching (D2) names speakers that the cluster rule misses. Without that proof the later change removes D2's rule and its code. Task 2.6 stays open until then.

While the values are absent, for either reason, today's cluster rule alone names speakers, and each profile keeps one centroid. No voice print is stored, because a print that can never join a voice has no use (D7), so the recurring-voice item (D8) never fires. Line splits, speaker lines, person links and the other parts of this change work on either branch.

### D5. One model load per recording

The stage decodes the audio once and loads the voice-embedding model once per recording, for every cluster and turn that it embeds. Today's per-cluster decode would repeat for every turn that this change embeds.

### D6. Diarisation stays behind the operator switch

This change keeps `EVERMATTER_DIARIZE`, the request's `diarize`, the supplied-transcript rule and today's sidecar build. A host that sets the switch diarises every recording, as today. Default-on diarisation is deferred to its own change (Deferred).

Why: a default couples the install, the upgrade, readiness and the launch, and each reads its settings from a different place today. The upgrade's build reads the service unit, readiness reads the service's environment, and the launch reads the operator's environment and the GPU's headroom. A default needs one settings resolver that all four share, which is its own change.

### D7. Voice prints are the owner's opt-in

The owner turns prints on with `evermatter voice-prints on`, at a terminal. The command shows a disclosure and asks for a typed confirmation, as `evermatter faces on` does, and records `consent_at`. The disclosure says what is stored, where, how long, how it is deleted, and that the other people's consent is not the owner's to give. The command refuses without a terminal, and no flag takes the confirmation. `evermatter voice-prints off` stops new prints and deletes every stored print, with counts. A print has no use while prints are off, and the store holds only strangers' templates. While the join values are absent, `on` records consent but stores nothing, and says so.

While prints are on, each cluster that no profile claims is stored as a print unless D2's share rule stops it. Its unnamed turns, from which the print is computed, must hold at least `min_print_seconds` of speech; the cluster's total does not count. A print holds its centroid, the Source ref, the cluster's turn spans and up to three sample line spans. It joins a voice by D4 and never joins a voice that already holds a print of the same recording. While the speaker policy lacks `print_join` or `print_margin`, no print is stored, even with prints on: a print that can never join a voice can never raise an item or be named, so storing a stranger's template would serve no purpose. `evermatter voice-prints on` then says that recurring voices wait for calibrated values, and stores nothing until they exist.

The store is a SQLite database in the account's private state directory with `PRAGMA secure_delete=ON`. Its registry family declares `rebuildable=True`, so backups leave it out. The process that reads a recording hands its prints over in a table of this store, and the job ledger gets a token only, because backups copy the ledger and it does not overwrite what it deletes. Publishing the recording takes the prints from there. Those of a result that was never published wait for the first sweep after one day. Today the sweep below deletes the prints of a removed recording, so they can outlive it until the next print or worker start, and the disclosure says so. Once `remove-saved-source` has shipped, the store's entry in its state-file registry is `clear`, keyed by Source ref, and removing a recording's Source deletes that recording's prints at once (task 3.3). The change that adds the join values waits for that removal (D4), because no print is stored before.

A sweep runs at each print write and at each worker start. It deletes each voice whose prints have all come from one recording for longer than `single_recording_days` (default 90, which covers a monthly series). It also deletes every print whose recording was removed. Only proof counts as removed: a folder or a page that cannot be read, a closed folder and a header that cannot be parsed keep the print, and the link of a profile too. So a print outlives its recording by one sweep at most, whatever removed the recording, unless the vault cannot be read whole. Then nothing goes until a later sweep can read it, and the log says so.

When a recording is diarised again, its old prints are replaced. A new print keeps the voice of the old print whose turns cover more than half of its speech, as `speaker_names.carry` carries names. Otherwise it joins by D4.

### D8. Recurring voices and their answers

When a voice holds prints of at least `recurring_after` recordings (default 2), the audit raises one `recurring_unknown_voice` item. Without the print join's values no voice reaches two recordings, so no item is raised (D4). It carries the voice id and quotes sample lines with their times. A caller sees a recording in the item only when it can see that recording's page. A recording it cannot see reads as absent, and an item that falls below `recurring_after` for that caller is not raised for it.

The item points to the existing "Keep a voice" action, which gains a voice id: `evermatter enroll-speaker --voice <id>` and the terminal Home's screen. The owner gives a new name, which enrols a profile from the voice's prints, or an existing profile, whose centroids the voice's centroid joins by D3. Each recording that holds the voice is relabelled through the speaker-name path, with page history, and the prints leave the store. Enrolment stays off the MCP surface.

An agent may relay three answers through one owner operation, `voice_prints.answer`, on MCP, the CLI and REST:

- **Not now.** It writes the review queue's dismissal with reason `deferred`. The item returns when the voice reaches one more recording, as a new signal version.
- **Ignore this voice.** The voice takes the state `ignored` and raises no item again. Later prints that join it are stored under D7's rules. It keeps at most `ignored_prints_max` prints: it drops the oldest and computes its suppression centroid again from the prints that it keeps.
- **Forget this voice.** Its prints are deleted. A later recording of the same person starts a new voice.

### D9. A profile can link to a person page

A profile MAY carry `entity`, the ref of a page whose type has the `person` trait. The service checks the trait when it links. A renamed page keeps the link through its ref; a removed page drops it, and the profile keeps its name. A speaker filter also matches the linked page's title and aliases.

### D10. A speaker-scoped search filters its passage

`find` already returns, for each hit, the passage that matched. With `speakers` and a query, that passage is filtered to the requested speaker's lines. Each line carries its start and its end. The end is the start of the next line; the last line's end, and the times of merged turns, read `unknown`. A hit whose passage holds none of the speaker's lines says so. Without a query, results are unchanged. A no-query listing of a speaker's lines would be a new read over every timed line.

### D11. Speech terms are vault data that a transcript's reader receives

A new registry, `speech-terms`, ships empty in the core pack and reads the vault overlay `_Schema/speech-terms.yaml`. Each entry is a term as it is spelled. The person or an agent adds one through `schema_memory` with the subject `speech-terms`.

The speech engine never receives the terms. A `read_page` result for a recording's page with its transcript body, and a `search_memory` reply with a recording hit that carries an excerpt or a passage, carry one field, `speech_terms`. It holds a label and the terms in registry order. The label says that speech recognition can misspell these terms, and that a similar word in the transcript reads as one only when the context supports it. The terms stop before the first one that would pass a character cap, so no term is cut. `left_out` then counts the rest, and the label says that `schema_memory` inspect lists them all. A search reply carries the field once, not per hit. An overlay that cannot be read, or that the registry finds invalid, gives the field with `unchecked` and no terms. The registry answers an invalid overlay with the shipped pack and an error finding, and that pack is empty, so `reader_field` treats the finding as a read failure. The gap then never reads as an empty list. The agent can then read "Kwellbrook" in a transcript as the listed "Quellbrook", and the stored transcript keeps what the engine heard.

A caller from whom anything could be withheld (`egress.caller_restricted`) gets no field. The list is the whole vault's, not part of the page that the caller may read.

Why not decode with the terms: a decode hint shares the decoder's context with the speech that it decodes, so it can make the decoder drop speech, and a stored transcript cannot get that speech back. Re-decoding stretches after the decode keeps the speech but costs a decode pass for each stretch. A read-time field changes no decode, works with every speech engine, and reaches transcripts filed before a term was saved. No stored text depends on the list, so the sidecar records no term state and no fingerprint. The terms in a person's vault are private, so fixtures and tests use invented terms.

**Which replies carry it.** One function, `speech_terms.beside`, decides for every reply: a page read, a search, and a video window read, whose `spoken` lines are the transcript's words. The Rust read engine can answer page reads and searches in place of Python, and it holds no vocabulary registry. The read door, which is Python and releases every reply of the engine, calls the same function on it. So both routes give the same field, the engine keeps its recordings, and a read without a transcript costs one look at the reply's keys. A test against a live service compares both routes byte for byte, for a listed name and for a broken list.

**Recall is the exception.** `recall_context` can quote a few timed lines of a recording on a lead (`recording_passage`), without the field. A recall reply has a fixed size, and the label with a full list would take the room of other leads. The lead is the note that cites the recording, so opening the lead does not bring the terms either. Only a read of the passage's own `read_ref`, the recording's page, does, and nothing in the recall reply says so. A misheard name in such a quote thus stands without a sign, as it does today. A short sign beside the passage is later work (task 4.5).

The other parts of this change that touch a reply need no rule. A search with `speakers`, which filters passages (D10) and resolves linked names (D9), is refused by the engine as an option. The review item for a recurring voice (D8) comes from `review` replies, which the engine does not serve, and recall takes its due rows from Python. The names in a transcript (D1 to D4) are stored text, which both read alike.

Rejected: write the field in Rust, which needs the registry with its overlay, its validation and its wording for each surface. Rejected: let the engine refuse each page with a media type while the vault lists terms. A search would then run nearly twice, and pictures and recalls would leave the engine too.

### D12. The restore estimate survives a restart and covers the wait

When a restore finishes, the service appends its bytes and seconds to a small state file that keeps the last `RECENT_RESTORES` entries. On start, it loads them as the recent throughput.

While a restore waits for its slot, the estimate comes from the bytes that every holder of the hydration budget holds, plus this restore's bytes, at the recent throughput. Its basis reads `bytes ahead and recent restores`. The answer says that another waiting restore may take the slot first, because waiters poll and there is no queue. The answer also carries `waited_seconds`. With no stored throughput, the estimate reads `unknown`.

### D13. The speech-stage defects

- **Out of memory.** A CUDA out-of-memory error in any batched GPU stage, the decode or language detection, ends the media child with a new exit status of the parent-child protocol. Before it exits, the child pins the job to unbatched stages in the job store, as each protocol status decides its own job's fate: sequential decoding, and language detection with `detection_batch_cpu`. No attempt is counted. The next child runs the job from a fresh device context. A second protocol exit for the same job takes today's rule. Automatic mode moves the job to the CPU, so on an automatic device the out-of-memory loop ends within two attempts. An explicitly pinned CUDA device keeps today's explicit-device contract and waits as for a busy GPU. The job stays pending, and the media status carries `gpu_wait` with the out-of-memory reason, which `doctor` reports. The job store keeps the free GPU memory that the ASR probe read before the failed attempt loaded its model. The busy-GPU recheck starts a child for the job only when the probe's reading exceeds that amount by at least the GPU free-memory floor (`EVERMATTER_GPU_MIN_FREE_GB`). That one setting is both the admission floor and this retry margin, and a comment where the gate is built says so, so an operator who zeroes it knows the margin goes too. A pinned job thus waits visibly and does not retry into the same failure. It holds back no other recording. When the amount is more than the whole GPU has, no wait can help, so the job fails and names the setting that allows the CPU.
- **Token check.** Today a failed token check raises, and the transcription fails. The stage instead decodes the file sequentially, because the plain batched pipeline would drop the rest of each open window. The sidecar records `asr_decoding: sequential` with `asr_decoding_reason: token-check`. The out-of-memory path records `out-of-memory` in the same field.

## Deferred

- **Default-on diarisation.** Default-on diarisation for hosts without the operator switch: deferred to its own change, which needs one settings resolver shared by install, upgrade, readiness and launch.
- **A word stored twice.** The batched options carry no word timestamps, so the stage cannot see a word repeated at a boundary, and no detection rule is defined. Turning on word timestamps changes the batched path and its window resumption, which needs its own measurement.
- **Gaps inside a closed window.** The model gives no sign of speech that it skipped inside a window that it closed. Finding such a gap needs a comparison with voice-activity spans and a measurement of false marks. A split adds such a gap only where a made-up phrase hides it (Risks).

## Scale

- Diarisation runs only where the operator switch is on, as today, so this change adds no diarisation to any other host.
- One decode and one model load per recording replace one decode per cluster. Turn embeddings run only for anonymous clusters and turns above `min_turn_seconds`.
- A line split decodes one short clip per crossing line.
- A print join is one product with the voice centroid matrix. Retention, the sweep, removal and `ignored_prints_max` bound the store.
- Speaker lines filter a passage that `find` already computed. No new index or read is added.
- The waiting estimate reads the budget's holders, a handful of rows.
- The speech terms field reads the registry's cached snapshot once per page read, search or video window that returns a recording's words, and the cap bounds its size. Other replies cost no registry read.

## Risks / Trade-offs

- **Per-turn wrong names.** A short turn gives a noisy embedding. Mitigation: `min_turn_seconds`, the margin, and a calibration that admits no more wrong names than today's rule, confirmed on held-out meetings, and a shown gain before the rule goes on (D4).
- **Clip decoding changes a line's words.** A part decoded alone loses its context. Mitigation: only crossing lines are split, a line stays whole when a part has no text or when the parts lack a word of it, and the sidecar counts both outcomes. A word can still change into another one, and a made-up phrase can take the place of real words without the comparison seeing it.
- **False recurrence.** Two similar voices can join one voice. Mitigation: the centroid join with a margin, no join within one recording, the item's sample lines from each recording, and "forget this voice".
- **Voice prints of other people.** Mitigation: the owner's opt-in after a disclosure, no backups, retention, the sweep after a recording is removed, and `off` deletes everything.
- **A real word read as a listed term.** An agent can map a word that only sounds like a term to that term. Mitigation: the label allows it only when the context supports it, the stored transcript keeps the engine's text, and task 4.3 checks it on a real model.
- **A rule without a shown gain goes on with the join values.** They switch on several centroids for each profile (D3) and the voice prints together. Mitigation: the later change first compares D3 with one folded average (D4).

## Migration

- Each existing profile's single centroid becomes its first centroid, with its sample count, and `centroid` and `samples` stay written (D3). A stored threshold equal to the former code default is dropped, so the record's floor applies. Any other stored value stays as the owner's override.
- A profile write that follows a failed read of an existing store file refuses, so the migration cannot overwrite the store with a partial copy. A missing file is an empty store, not a failed read.
- The voice-print store and the throughput file start empty. No page is migrated.

## Open Questions

None that block the build.
