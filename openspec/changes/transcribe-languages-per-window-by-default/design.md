## Context

The speech stage turns an audio or video Source into a timed transcript. Three engines can run it:

- faster-whisper on Linux and Windows: batched on every device, at a batch size per device from policy data, and sequential only after a CUDA out-of-memory error;
- an ONNX build of Whisper on CPU, which Cloud runs;
- mlx-whisper on Apple silicon.

Today each engine detects one language per recording and forces it on every decoding window. faster-whisper detects on the first windows of speech; the ONNX engine detects on the first spoken window and carries the token forward; mlx-whisper detects once per file. When the speaker changes language later, Whisper receives the first language's token and writes the new speech as a fluent translation into that language. The sidecar records one language with a high probability, so nothing downstream can see the fault.

faster-whisper already offers a per-window mode (`multilingual=True`). It re-runs language detection on the encoder output of every window, in the batched and the sequential path, and puts the detected token into that window's prompt. The product exposes this mode only on request, and the other two engines refuse it.

On public bilingual test cases built from FLEURS, the per-window mode removed most of the wrong-language speech on sustained switches, quiet second speakers and noisy gaps, at the same speed. It also exposed a second loss: where the speech changes language inside a window, Whisper often stops early and the pipeline drops the rest of the window. The batched pipeline drops it outright. The sequential pipeline and the ONNX loop drop it when the window ends on a single timestamp. Decision 10 recovers that speech on the batched path and in the ONNX loop. One limit remains: a window that holds two languages is decoded in one of them, and detection confidence does not flag such windows; no flag marks them. Rapid alternation and short minority passages keep more wrong-language text than sustained switches.

Downstream, a reprocess keeps the old text on a superseded `.prior-N` page, but nothing tells the owner that notes compiled from the old text need revision. The compile proposal carries no speech facts. No route lists the recordings that the one-language rule may have damaged.

## Goals / Non-Goals

**Goals**

- A recording that changes language transcribes each passage in the language spoken, with no request and no file splitting.
- The sidecar says which languages were heard, for how much of the speech, where, and which passages are doubtful.
- The compile step sees those facts.
- Owners can find recordings transcribed under the one-language rule and reprocess them. A reprocess that changes the text flags each note compiled from the old text for revision in place, with no duplicate note and with the old text kept.

**Non-Goals**

- A separate language-identification model. It would add a dependency and a download. This change reopens it only if no Whisper arm separates close languages.
- Word-level language switches inside one sentence. Whisper decodes a window with one language token; this change states that limit and does not work around it.
- Per-window detection on mlx-whisper. It needs a run on Apple hardware first.
- Translation. The engine transcribes; it never translates.
- Per-segment languages on an attached speech result. The attach route's contract belongs to an open change. An attached transcript decoded per window on the owner's machine already has the right text; the cell records the attached facts as given, without spans.
- Resume and the switch rule on the sequential faster-whisper path, which now runs only after a CUDA out-of-memory error. It keeps the library's own window splitter and its stated loss.

## Decisions

### 1. Detect per window on each engine's own windows

Per-window detection becomes the default on faster-whisper. On the ONNX engine it is built behind the policy switch `decoding.per_window`, and its continuation (decision 10) behind `decoding.continue_single_timestamp`; both ship set to false until gate O of the held-out run shows that the per-window ONNX decode holds; its int8 arithmetic differs between CPU architectures, and gate O decides the later change that sets them to true. Each engine keeps its own windows and runs detection on the encoder output it already computes for decoding. There is no second encoder pass and no second chunking.

- **faster-whisper.** The product passes `multilingual=True` unless a request, a pin or the configuration names one language. Both decoding paths then detect per window.
- **ONNX.** `_recognize` already detects when it receives no language. The transcribe loop stops carrying the first window's token forward, so every spoken window detects for itself. Each window's language is kept in the resume record, so a resumed run keeps the languages of the windows it already decoded. The ONNX engine iterates on the development set. Its default changes only if per-window detection with the continuation of decision 10 passes the held-out decision run's ONNX gate against today's default, for accuracy and for CPU cost per hour of audio.
- **mlx-whisper.** It keeps one language per file and records `asr_language_mode: single`. Decision 8 makes that visible.

Rejected: a separate detection pass followed by a re-decode of each region with its language through `clip_timestamps`. It runs the encoder twice. It cuts clips on its own 30-second grid instead of the engine's speech-packed windows, and each clip loses the silence removal that the engine's VAD gives.

### 2. Record what the engine detected through one narrow hook

The library does not report which language it chose for each window. The product records it at the one call that makes the choice: the CTranslate2 model's `detect_language`.

1. For each decode, the backend makes a shallow copy of the cached `WhisperModel` and replaces the copy's `model` attribute with a recording proxy. The proxy passes every other call through. It records each `detect_language` result in call order and returns it with the language that decision 11 chooses moved to the front, because the library decodes each window with the first entry. The shared model is never changed, so concurrent work is not affected.
2. On the batched path, a subclass of `BatchedInferencePipeline` overrides `forward`. It pairs each chunk's `offset` with that chunk's detection result, in chunk order. Each segment names its chunk through its `seek` value, which the library derives from that offset. The hook reads no other chunk metadata: in 1.2.1 a chunk's `segments` list omits the first speech piece of every chunk after the first.
3. On the sequential path, the library detects at the top of each window and yields that window's segments before it moves on. The language of a segment is therefore the latest detection when the segment is yielded.

The hook depends on library internals: the call `self.model.model.detect_language(encoder_output)` in `generate_segment_batched`, the signature of `forward`, and the per-chunk `offset` and mel layout that the tail resume in decision 10 reuses. The dependency is pinned to `faster-whisper>=1.2.1,<1.3`. A test that runs the real library fails if any of them moves, or if the library stops decoding a window with the first entry of the detection result. The `av<19` bound already waits for a faster-whisper release with a decoder fix; when that release arrives, the call-site test decides whether this pin can move with it.

The ONNX engine needs no hook. Its loop calls its own `_detect_language` and attaches the result to each segment directly.

### 3. One sidecar contract for every engine

Each segment carries the language it was decoded in. The sidecar derives its facts from those segments, with one definition for every engine:

| Field | Meaning |
|---|---|
| `asr_languages` | Each language's share of the decoded speech seconds, as a mapping from code to share. The shares sum to 1. |
| `asr_language` | The language with the largest share. |
| `asr_language_probability` | The duration-weighted mean probability of the segments decoded in `asr_language`. A segment carries the probability that its window's detection gave to the language the segment was decoded in. It stays null when the language was requested or configured. |
| `asr_language_spans` | Merged time spans per language, in recording order. A run of segments in one language forms one span. A span shorter than the policy's minimum merges into its neighbour only for this list; the transcript lines keep their own language. The list is bounded by the policy's span limit, and an overflow sets `asr_language_spans_truncated: true`. |
| `asr_language_mode` | `multilingual` when the engine detected per window, `single` when it read one language for the file. |

A recording with no decoded speech records no language and no probability. Today such a sidecar records a language that the engine guessed from silence.

A multitrack recording merges its tracks' facts: shares are weighted by each track's speech seconds, spans are merged in time, and the dominant language follows from the merged shares.

The minimum span and the span limit are policy data in `media_models.json`, under each engine's policy, with a new policy revision. No language list and no language-specific rule enters code.

### 4. The default is not a pin; a request still is

Today the multilingual mode pins on the sidecar: a later run reads `asr_language_mode: multilingual` as a request. With per-window detection as the default, that rule would turn every new sidecar into a pin and override `EVERMATTER_ASR_LANGUAGE`.

The precedence becomes:

1. a language code or a mode requested on the call;
2. a language code or a mode pinned on the sidecar by an earlier request;
3. the configured language (`EVERMATTER_ASR_LANGUAGE`);
4. detection: per window where the engine supports it, else once per file.

A pin is read from `asr_language_requested` for a code and from the new field `asr_language_mode_requested` for a mode. Only a request writes either field. A sidecar written before this change pins the multilingual mode when it records `asr_language_mode: multilingual` together with `asr_language_source: requested`, which only a request could produce.

`multilingual: false` asks for one language detected once. `multilingual: true` asks for per-window detection and still fails on an engine that cannot do it, as today. An omitted `multilingual` means the default. The schema keeps omission distinct from `false`, so a request that carries a language code and no mode is not a conflict.

### 5. Flag the passages a reader should doubt

The sidecar records `asr_flags`: a bounded list of time spans, each with one reason.

- `repetition`: a segment whose compression ratio exceeds the policy's `compression_ratio_threshold`. The batched path does not re-decode such a segment at a higher temperature, so a repetition loop reaches the transcript.
- `language_uncertain`: a window decoded in a language whose detection probability is below the policy's language threshold, or a window whose change of language decision 11 held back.
- `text_dropped`: a resumed tail whose decode still looped after its one repair. Its text is dropped, so the transcript shows nothing there and the span claims no language; the flag says that speech was lost, not that its language is in doubt.
- `language_mixed`: a window whose slices of encoder output, at the policy's slice length, are detected as different languages, each with at least the policy's slice probability. Detection on a slice reuses the encoder output that decoding computed, so it costs one detection step per slice and no encoder pass.

The thresholds, the slice length and the list's bound are policy data. The ONNX decoding policy already declares `compression_ratio_threshold`. The faster-whisper policy declares it explicitly, at the library's current default, and passes it to the decoder, so the decoder and the flag read one value.

`language_mixed` finds only part of the windows that hold two languages: a slice is short, and its detection is weak. Gated at a high probability it rarely fires on one-language speech. The held-out run measures its precision, and the flag ships only if that precision holds. The first held-out run found its precision below that bar, so the shipped faster-whisper policy declares no slice length: no slice detection runs and no `language_mixed` flag is written there. A benchmark run can turn slices on through a policy patch to report the flag again. On the ONNX engine the flag needs a decoder graph that accepts a shorter encoder output; the build checks this, and without it ONNX sidecars carry no `language_mixed` flag.

The flags do not change the transcript text. They tell the compiling agent and the owner where to look.

### 6. The compile proposal carries the speech facts

For an audio or video Source, the compile proposal carries `asr_languages`, `asr_language_spans`, `asr_flags` and `asr_language_mode`. The spans and flags are cut at a per-Source bound, so a proposal that names many Sources stays within the tool reply budget; a cut list is marked as truncated.

For a Source that the audit family of decision 8 lists, the entry also carries a warning to check the languages before compiling, with that family's action.

The agent guidance tells the compiling agent to write in the spoken language, to keep an original line next to any translation, and to treat a flagged passage as doubtful.

### 7. A checked reprocess re-decodes only where another language was heard

A plain reprocess keeps its contract: it decodes again. A reprocess with `check_languages: true` first detects the language in each window, without decoding text. The check lays the engine's window length over the engine's own voice-activity speech, so its windows match the windows a decode would use.

- The reference language is the recorded `asr_language`. A sidecar written before the language facts existed records none; its reference is then the language that the one-language rule forced, which is the top-1 language of the first window of speech of each checked track, where the old default detected. A reference taken from the check's own windows would keep a recording that the old decode wrote wholly in another language.
- When no language other than the reference holds at least the policy's minimum speech seconds, the job keeps the transcript. It records `asr_language_check` on the sidecar: the result, the speech model and the detection settings it ran under. The audit finding in decision 8 then clears from the sidecar alone.
- Otherwise the job decodes per window as usual.

A recorded check stays valid while the speech model and its detection settings are unchanged. A policy revision that changes only decoding options does not reopen it.

The check exists because re-decoding a one-language recording changes its text slightly. Each change would flag the notes compiled from it for revision, though nothing was wrong. The minimum keeps one doubtful window from causing that. The check costs one encoder pass and one detection step per window, and no text decoding.

`check_languages` cannot be combined with a language code or `multilingual: false`: both force one language, so there is nothing to check.

The check applies decision 11's rule to its window detections, starting from the reference language and looking ahead across the whole recording, not only within a batch. One weak window between windows of the recorded language therefore does not count. On an engine whose policy declares no switch rule, each window counts in its own top-1 language. The recording's last window has no next window, so, as in a decode, its weak change counts as another language only at the policy's `last_window_probability`. The check predicts what a decode would produce, so it keeps the decoder's rule even there: a one-language recording whose last window changes at that confidence for at least the minimum seconds is decoded again, and its notes are flagged outdated.

The check has the decoder's own limit: a short passage inside a window of the other language is not detected. The spec states this. On an engine that reads one language per file, `check_languages` fails with the next action that decision 8 names for that engine.

### 8. An audit finding lists one-language transcripts

A new audit family, `single_language_transcript`, lists the completed speech Sources whose transcript may hold silent translation:

- a sidecar that shows one language detected once for the whole file: mode `single` or absent, with source `detected`;
- a sidecar with no `asr_language_source` at all. Sidecars written before the sidecar recorded its language source carry none, and they were decoded under the same one-language rule.

It excludes:

- a recording whose language was requested or configured;
- a recording with no speech;
- a recording whose language check (decision 7) passed under the current speech model and detection settings.

Each finding names the recorded language, if any, the speech seconds and the notes in `ingested_into`. Its action depends on how the transcript was made:

- faster-whisper or ONNX: a `process_media` reprocess with `check_languages: true`;
- mlx-whisper: give a language code, or reprocess on an engine that detects per window;
- a transcript attached from another machine: re-run it on that machine and attach the result again.

A Source transcribed by mlx-whisper stays listed until per-window detection exists there, which keeps the engine's limit visible.

The family is registered in attention but stays out of the default attention union. After the release it lists every older transcript at once, and the daily front door should not fill with a one-off backlog. The user note and the media skill name the way to list it.

### 9. A text-changing reprocess is traceable and flags its notes

A reprocess that replaces a Source's text already keeps the old text on a superseded `.prior-N` page. It writes that page in the same atomic batch as the new sidecar. This change adds four things.

1. **A history entry.** The same batch adds a machine-generated `reprocess` entry for the Source to the vault log, through `plan_log_writes`. The Source's page history then shows when its text changed.
2. **A replacement stamp.** The same batch writes `extraction_replaced_at` on the sidecar, with the time of the write. Only a reprocess or a publish of supplied text that replaces completed text writes it. A first extraction and a checked reprocess that keeps the text do not.
3. **An `outdated` derivative.** The `unprocessed_source` family gains one derivative reason. A live note named in `ingested_into` that cites the Source is `outdated` when its `updated` stamp is older than the Source's `extraction_replaced_at`. A bare date counts as older on the same day. The Source stays a finding while any live derivative is `outdated`, and the finding names those notes. Its action tells the agent to revise each note in place against the new text and to create no new note.
4. **A refresh.** The media publish refreshes the due-state rows of the Source it writes, as a governed write does. Today the media publish does not, and only a reconcile catches up.

The finding clears from corpus truth. When the agent edits an outdated note, the edit stamps `updated` and refreshes the rows of every Source the note cites, so the note stops being `outdated`. A triage decision `handled` also hides the finding until its fingerprint changes.

`ingested_into` stays as it is. Clearing it, as a recap revision does, would put the Source back in the compile backlog as uncompiled and invite a second note. A media Source's notes are separate pages that need an edit, not a rebuild.

The predicate reads the stamp, not the speech facts, so it covers every replaced extraction: a speech re-decode, an OCR reprocess and a publish of supplied transcript text over a completed one. Prior pages written before this change carry no stamp on their Source, so the release raises no findings for older reprocesses. The language check in decision 7 keeps one-language recordings from being re-decoded, so a reprocess that changes nothing and still flags notes stays rare.

Known limit: any edit of the note after the reprocess clears its `outdated` reason, even one that did not revise it. The agent guidance asks the agent to revise the note against the new text whenever it edits a note that the finding names.

Rejected:

- **A stored "revision owed" list on the Source.** It would be a second record of what the stamp and the note's `updated` already show, and it would need its own clearing write.
- **The newest prior page's stamp as the predicate.** Prior pages exist from before this change, including some whose notes were already revised. The release would flag all of them at once.

### 10. The decode unit

On mixed-language audio, the batched pipeline loses more speech than it mistranslates. When a window's language token does not match the speech that follows, Whisper often emits end-of-text early, and the batched pipeline never decodes the rest of that window. The sequential pipeline resumes from the last timestamp, except after a single-timestamp ending. On the public test cases it gained nothing on rapid alternation, wrote text over noise, and took much longer than the batched pipeline.

The batched path therefore gains a **tail resume**. After a batch decodes, the hook finds each window whose last segment ends more than a policy-set number of seconds before the window's speech ends. It slices that window's own mel frames from the last segment's end, pads them, and decodes the tails of the batch together through the library's `forward`. Each tail runs its own language detection, so a tail in the other language decodes in that language. A tail that stops early again resumes again, up to a policy-set limit. A window with no decoded segment is not resumed, because the same input would give the same output. A resumed segment ends no later than its window's speech.

On the public test cases, one-language windows never stopped early at the engine's default window length, so resume left their transcripts byte-identical. On mixed and noisy cases it recovered most of the lost speech, at a small time cost.

The ONNX loop advances to the last timestamp after a window that ends on two timestamps. After a window that ends on a single timestamp it skips to the window's end, which drops the rest of the window in the same way. The loop now advances to that last timestamp instead, and the next window detects its own language. When the advance would make no progress, the loop moves on by the whole window, so it cannot stall. Each window's voice-activity filter still skips silence.

The same filter also decides where a window starts. The loop reads the voice-activity segments it already computes for the coming window: when the first speech segment opens after the window's own start — noise, then speech inside one window — the window starts at that onset instead. Before, any speech in the window decoded the whole window, so a window that opened on noise wrote one segment over the noise and the speech, with words that were never said there, and swallowed the onset's first words. A window that already opens on speech is unchanged, and a window with no speech still advances whole, so nothing can stall. The shift changes what the decoder sees under either switch, so both decoding revisions move and a partial transcript from the older decode is not resumed.

The sequential faster-whisper path, now only the fallback after a CUDA out-of-memory error, keeps the library's splitter and its loss after a single-timestamp ending. The deferral is a Non-Goal above.

Rejected:

- **A routing rule over detection confidence for language changes.** On the mixed cases, forcing each window to its true majority language gained nothing over the library's own per-window choice, so no rule can improve how changes are caught. Decision 11 adds a rule for another purpose: it keeps one-language recordings from flipping.
- **A split on detection over slices of the encoder output.** The slices cost almost nothing, but their answers were too weak to decide a split. A split rule would have cut many one-language windows.
- **Per-segment language labels in a mixed window.** After the second held-out run the owner chose a third round that labels each segment, not each window. The design was to find foreign spans inside a window and decode them through the tail machinery. Its gate was an offline test on recorded development detections, run before any code: the trigger had to find most mixed windows while its extra decodes stayed a small share of the one-language decode's time. Two triggers were tried: top-1 on fixed slices of the encoder output, then full language distributions per voice-activity group with margin and agreement rules. Neither came close. Within the cost cap, even a perfect trigger could reach only a minority of mixed windows, because each foreign span costs a fresh encode and decode, and false fires came from noisy detection in low-resource languages. A trigger tuned only to the windows at a boundary between two stable runs was not tested. The time-boxed round therefore keeps window labels, and the third held-out run measures the repairs alone. The per-group detection code stays as a diagnostic that only a benchmark policy patch turns on.
- **The sequential pipeline on GPU.** See above.

**Window length stays at the engine default of 30 seconds.** Shorter windows reduce wrong-language text in rapid alternation and short minority passages, with or without resume. But on the public one-language cases they raised the error rate with an interval that excluded zero, and one-language recordings are the common case. Resume at the default length kept one-language transcripts identical, cut mixed-language errors, and stayed within the GPU time budget.

The limit that remains: inside one 30-second window, a short passage in another language, or rapid alternation, can be decoded in the window's main language. The spec states it, and no flag marks those windows. The limit also bounds the sustained-alternation check: even routing each window to its true majority language leaves little room under that bound, so a candidate with window labels passes it only narrowly.

Timing: Whisper can place a segment's start inside the padding that the voice activity filter leaves at the end of a speech piece, so a segment's start can fall before a removed silence. This happens in ordinary windows as well as resumed ones. The evaluation counts timestamp faults per arm, and the decision requires no more than today.

### 11. A window changes language only on a confident or confirmed detection

Per-window detection can pick the wrong language for one window of a one-language recording: a short resumed tail, or a window where two related languages score close together. The rule below assumes that such a flip is one window between windows of the right language, while a real change of language lasts beyond one window. A weak real change that lasts only one window is held back too, which is the rule's cost in rapid alternation.

Confidence alone cannot separate those flips from true changes. The model detects some languages with low confidence even when it is right. A rule on confidence alone would decode the first windows of a change into such a language in the previous language, which is the silent translation this change removes. A change of language therefore needs confidence or confirmation:

- A window keeps its own top-1 language unless its top probability is below the policy's `switch_probability`, the next main window is detected in the previous window's language, and either that language scores at least `hold_min_probability` in the window itself or the window's top-1 scores below `hold_min_top_probability` (the repairs below give the reason).
- Such a window decodes in the previous window's language, and `asr_flags` marks it `language_uncertain`. A weak change is held back only on evidence of an isolated flip: the next window returns to the previous language.
- Confirmation asks only that the next window leave the previous language, not that it agree on the new one. The model splits some languages between two close codes from window to window, and a change into such a language would otherwise never be confirmed.
- The first window compares with the language that the engine resolved for the recording before decoding. That can be a vote over several file-level detections, so the rule reads the resolved language, not the last detection. Main windows decide in recording order.
- A resumed tail compares with the language its own window decoded in, reads `tail_switch_probability` in place of `switch_probability`, and looks ahead to the next main window, across the batch boundary the same way its own window does. A tail never changes the language that the next main window compares with.
- The batch's last window looks ahead to the next batch's first window: the pipeline detects that window's language on its own features with the same encode and detection call the batch uses, so the decision does not depend on the batch size. The early detection is reused as that window's own detection when its batch arrives, so no window is detected twice. The recording's last window has no next window, so it keeps the previous language below the policy's `last_window_probability` and takes its own top-1 at or above it. This costs one extra window's encode and detection per batch boundary.
- A held-back window can still be a real change: the held decode then repeats one line across adjacent segments, each too short for the decoder's own compression check to catch. When a held window's decode repeats one normalised text in at least `redecode_repeats` adjacent segments or exceeds `compression_ratio_threshold`, and its top-1 reaches `hold_min_top_probability`, the window decodes once more in its top-1 language and the second decode is kept; its record carries `redecoded`, and `asr_flags` keeps `language_uncertain`. Cost bound: at most one extra decode per held window, and the rule holds only weak isolated flips, so re-decodes stay a small share of windows.

The repairs keep the same shape at the rule's edges. A hold does not return to a language that scores below `hold_min_probability` in the window itself, unless the window's own top-1 also scores below `hold_min_top_probability`. When both scores are weak the model reads neither language well, and taking the weak top-1 decoded one development recording as a translation, so the window keeps the previous language and its `language_uncertain` flag. Because `tail_switch_probability` equals `hold_min_top_probability`, the floor never moves a tail: a tail with a confident top-1 is taken anyway. A resumed tail reads the lower `tail_switch_probability`, and the recording's last window uses `last_window_probability` because no next window can confirm it.

Compression-looping decodes get one repair, and the repair never decodes in a language the window barely scores, because a fluent decode in such a language is a translation that passes the loop check. A held window or held tail decodes once more in its top-1 only when that top-1 reaches `hold_min_top_probability`. A window taken in its top-1 decodes once more in the previous window's language only when the window scores that language at least `hold_min_probability`. Otherwise the looping decode stays, and `asr_flags` marks the window `repetition` over its span by the same whole-window rule the decoder uses, since one line repeated over short segments loops while no single segment does. The first decode is kept when the repair still loops. A tail that still loops keeps no text over its region, claims no language and is flagged `text_dropped`.

Cost bound: each looping window and each held tail decodes at most once more, alone through the same `forward`. The re-decodes are not batched, because they are rare: a small share of main windows loop, and the floors make re-decodes rarer still. A looping decode can run to the token limit, so the CPU development arms measure this cost on the path where it is largest. A segment starts at its first timestamp token, and voice-activity restoration moves a start within `start_snap_seconds` of a removed span to the next speech interval of the recording's whole voice-activity list (the per-window lists omit each later window's first chunk), because the library otherwise places both at the window or interval boundary.

The rule needs the next window's detection before the current window decodes. Only the faster-whisper batched path has it: the library detects all windows of a batch in one call, then decodes them, and the hook detects the next batch's first window one batch early. The sequential faster-whisper path and the ONNX loop detect each window just before they decode it, and the next window's start depends on that decode, so they apply no rule. Without a rule, a one-language recording can drift into a closely related language for a few windows. A rule without look-ahead holds such windows, but it also holds a real change into a language that the model detects with low confidence, and decodes the new speech in the previous language, which is a silent translation. faster-whisper therefore decodes in batches on CPU as well, at the policy's `cpu_batch_size`; the library's published CPU benchmark shows batched decoding faster than sequential, at more memory. The sequential path remains the fallback after a CUDA out-of-memory error, and a batch size of 0 selects it. The ONNX loop applies no rule, and gate O decides its default on the held-out set.

The threshold is policy data per engine and model, and 0 disables the rule. Its value comes from the development cases, and the held-out run checks it on cases that the tuning never saw. The rule is a layer of its own: the held-out run ships it only if the decode without it fails a check that the decode with it passes.

### 12. Revert safety

`AsrFacts.from_payload` ignores unknown fields from this change on, so a later revert of a further change does not reject job results. A revert of this change to the current release rejects an in-flight job result that carries the new fields. The job then fails with its existing durable reason, and a retry decodes it again. Sidecars need no migration: the current release reads unknown frontmatter fields without error.

After such a revert, a sidecar written by this change records `asr_language_mode: multilingual`. The current release reads that as a pin. On faster-whisper the pin decodes per window, which is the intended behaviour. On the ONNX engine and mlx-whisper, a reprocess of such a sidecar fails with the existing next action: name a language. No upgrade barrier is needed, because a rollback or a restore undoes the change.

## Risks / Trade-offs

- **A window that holds two languages decodes in one.** Rapid alternation and short minority passages are no worse than today, but they keep wrong-language text. The spec states the limit, and no flag marks such a window. The sustained-alternation check has little room under its bound for the same reason (decision 10).
- **False switches in one-language speech.** Per-window detection can pick a close language for one window of a one-language recording. A long one-language recording can show such flips, most often on short resumed tails. On the batched path, decision 11 holds back a weak change that the next window does not confirm, and the checked reprocess applies the same rule. Two adjacent windows that flip away from the recording's language pass as a change. A weak true change that lasts one window before the speaker returns is held back; the flag marks it. The sequential fallback and the ONNX loop apply no rule, so a flip there reaches the transcript. Gate O checks the ONNX loop on long one-language recordings.
- **CPU memory.** A batched CPU decode holds the decoder's memory for every window of a batch. The CPU batch size is policy data, measured on development cases and frozen before the held-out run. A `MemoryError` in the first batch decodes the file sequentially, as a CUDA out-of-memory error does; a process that the operating system kills for memory cannot fall back.
- **Guards the batched pipeline lacks.** The batched pipeline decodes at the first temperature only and does not skip a window on the no-speech threshold. On CPU, as already on GPU, a repetition loop or a line hallucinated over silence can reach the transcript. The repetition flag marks the first; the held-out run's noise cases measure the second on CPU.
- **A language the model does not recognise.** Whisper transcribes such a language as its closest supported neighbour, with high confidence, in both modes. Per-window detection does not fix this; a requested language does, when the model supports it.
- **Close languages.** Detection can confuse close languages on short windows. The held-out run measures a close pair. If no arm separates it, the work stops and asks the owner whether to add a language-identification model.
- **Library internals.** The hook depends on two call sites in faster-whisper. The version pin and the call-site test turn a silent break into a failed build.
- **Cloud CPU cost and accuracy.** Per-window detection adds one decoder step per window on the ONNX engine. Its default changes only if the held-out run's ONNX gate passes, for accuracy and for CPU cost per hour of audio against its budget.
- **mlx-whisper stays one language per file.** The audit finding keeps that visible until a run on Apple hardware proves the per-window path.

## Migration Plan

1. Release the change. New transcripts decode per window by default. Existing sidecars keep their text.
2. The audit finding lists Sources transcribed under the one-language rule.
3. An owner or agent runs the finding's action. The checked reprocess keeps one-language recordings as they are and re-decodes the rest.
4. Each text-changing reprocess flags the notes compiled from the old text. The owner or agent revises those notes in place.

Undo: set `EVERMATTER_ASR_LANGUAGE`, or pass a `language` or `multilingual: false` on the call, to force one language. A revert of the release follows decision 12.
