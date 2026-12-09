## ADDED Requirements

### Requirement: Each Decoding Window Is Transcribed In Its Own Language

When no request, pin or configured language names a language, an engine that supports it SHALL detect the language in every decoding window, on the encoder output that decoding computes, and SHALL decode that window in the detected language. faster-whisper SHALL detect per window. Another engine SHALL detect once per file and SHALL record `asr_language_mode: single`. The speech stage SHALL transcribe and SHALL NOT translate.

#### Scenario: A recording switches language part-way

- **WHEN** a recording holds a long passage in one language followed by a long passage in another, and no language is requested, pinned or configured
- **THEN** each passage's transcript lines are in the language spoken in it
- **AND** the sidecar records `asr_language_mode: multilingual` and both languages in `asr_languages`

#### Scenario: A one-language recording stays in its language

- **WHEN** faster-whisper decodes in batches a recording that holds speech in one language that the model recognises, and each window that the model detects as another language is a weak, isolated detection as the switch rule defines it
- **THEN** every transcript line is in that language
- **AND** `asr_languages` names that language with a share of 1

#### Scenario: A window that holds two languages

- **WHEN** one decoding window holds speech in two languages
- **THEN** the window is decoded in one of them, which is a stated limit of per-window detection

#### Scenario: A resumed ONNX run keeps each window's language

- **WHEN** an ONNX transcription stops part-way and resumes from its progress record
- **THEN** the windows decoded before the stop keep the languages they were decoded in
- **AND** each window after the stop detects its own language

#### Scenario: mlx-whisper reads one language

- **WHEN** mlx-whisper transcribes a recording and no language is requested, pinned or configured
- **THEN** it detects one language for the file
- **AND** the sidecar records `asr_language_mode: single` and `asr_language_source: detected`

### Requirement: A Window Changes Language Only On A Confident Or Confirmed Detection

On faster-whisper's batched path, a changed window SHALL hold the previous language only when its top probability is below `switch_probability` (`tail_switch_probability` for a tail), the next window detects that language, and the window scores it at least `hold_min_probability` or its top-1 below `hold_min_top_probability`. The first window compares with the recording's language, a tail with its window. The last window needs `last_window_probability`. A hold is flagged `language_uncertain`.

#### Scenario: A weak foreign detection in a one-language recording is held back

- **WHEN** one window of a one-language recording is detected as a related language with a top probability below the switch probability, and the next window is detected in the recording's language
- **THEN** that window decodes in the recording's language
- **AND** `asr_flags` holds the window's span with reason `language_uncertain`

#### Scenario: A confident change of language is taken

- **WHEN** the speaker changes language and the first window of the new language has a top probability that reaches the switch probability
- **THEN** that window decodes in the new language

#### Scenario: A weak change that the next window confirms is taken

- **WHEN** the speaker changes to a language that the model detects below the switch probability, and the next main window is not detected in the previous language
- **THEN** the window decodes in its own top-1 language

#### Scenario: A path that decides each window alone applies no rule

- **WHEN** the sequential faster-whisper fallback after a CUDA out-of-memory error, or the ONNX engine, decodes per window
- **THEN** each window decodes in its own top-1 language

#### Scenario: A weak flip at a batch's last window is held on any batch size

- **WHEN** the last main window of a batch is detected in another language below the switch probability, and the first window of the next batch is detected in the previous language
- **THEN** the window decodes in the previous language, exactly as if the flip had sat inside the batch

#### Scenario: The recording's last window holds a change below the last-window probability

- **WHEN** the last main window of the recording is detected in another language below the switch probability and below `last_window_probability`
- **THEN** it decodes in the previous window's language, because no next window can confirm the change

#### Scenario: The recording's last window takes a change at the last-window probability

- **WHEN** the last main window of the recording is detected in another language below the switch probability but at or above `last_window_probability`
- **THEN** it decodes in its own top-1 language

#### Scenario: A weak change is not held to a language the window barely scores

- **WHEN** a window's top-1 language differs from the previous window's below the switch probability, the next window is detected in the previous language, the previous language scores below `hold_min_probability` in the window itself, and the top-1 scores at least `hold_min_top_probability`
- **THEN** the window decodes in its own top-1 language

#### Scenario: A weak change is not taken to a weak top language either

- **WHEN** a window's change is held by the rule above, the previous language scores below `hold_min_probability`, and the window's top-1 scores below `hold_min_top_probability`
- **THEN** the window keeps the previous language, because the model reads neither language well
- **AND** `asr_flags` holds the window's span with reason `language_uncertain`

#### Scenario: A confident tail change is taken

- **WHEN** a resumed tail is detected in another language with a top probability at or above `tail_switch_probability` but below `switch_probability`
- **THEN** the tail decodes in its own top-1 language

#### Scenario: A CPU decode batches and applies the rule

- **WHEN** faster-whisper decodes on CPU and the policy's `cpu_batch_size` is above 0
- **THEN** it decodes in batches of that size and applies the switch rule

#### Scenario: A switch probability of 0 turns the rule off

- **WHEN** the policy's `switch_probability` is 0
- **THEN** each window on the batched path decodes in its own top-1 language

### Requirement: A Held Window Whose Decode Repeats Decodes Again In Its Own Language

When a held window's decode repeats one normalised text in at least `redecode_repeats` adjacent segments, or exceeds `compression_ratio_threshold`, and its top-1 scores at least `hold_min_top_probability`, the window SHALL decode once more in its top-1 and keep that decode and its `language_uncertain` flag. Below that floor the window SHALL keep its first decode, because a decode in a language the model barely reads is a translation.

#### Scenario: A held window whose decode repeats decodes again in its own language

- **WHEN** a held-back window's decoded segments repeat one normalised text in at least `redecode_repeats` adjacent segments
- **THEN** the window decodes once more in its top-1 language, the second decode is kept
- **AND** `asr_flags` keeps the window's span with reason `language_uncertain`

#### Scenario: A held window whose decode loops decodes again in its own language

- **WHEN** a held-back window's decoded text exceeds `compression_ratio_threshold`
- **THEN** the window decodes once more in its top-1 language and the second decode is kept

#### Scenario: A held window whose decode does not repeat keeps the held language

- **WHEN** a held-back window's decoded segments show no run of identical normalised text and its text does not exceed `compression_ratio_threshold`
- **THEN** the window keeps the language it was held in

#### Scenario: A held window with a weak top language keeps its decode

- **WHEN** a held-back window's decode repeats, and its top-1 scores below `hold_min_top_probability`
- **THEN** the window keeps its first decode and the language it was held in

### Requirement: A Window Whose Decode Loops Decodes Again In The Previous Language

When a window that was not held back loops past `compression_ratio_threshold`, the previous window's language differs from its top-1, and the window scores that language at least `hold_min_probability`, the window SHALL decode once more in that language. It SHALL keep the second decode only when that decode does not loop. Otherwise the window SHALL NOT decode again, and the loop keeps its `repetition` flag.

#### Scenario: A looping window keeps a clean re-decode in the previous language

- **WHEN** a window that decoded in its own top-1 language loops, the previous window's language differs, and the re-decode in that language does not loop
- **THEN** the re-decode is kept and the window's language is the previous window's language

#### Scenario: A looping window keeps its first decode when the re-decode loops

- **WHEN** a window that decoded in its own top-1 language loops and its re-decode in the previous window's language also loops
- **THEN** the first decode is kept

#### Scenario: A looping window is not re-decoded in a language it barely hears

- **WHEN** a window that decoded in its own top-1 language loops, and it scores the previous window's language below `hold_min_probability`
- **THEN** the window keeps its first decode and is not decoded again
- **AND** `asr_flags` holds the window's span with reason `repetition`, even when no single segment exceeds the threshold

### Requirement: Batched Decoding Resumes A Window That Stopped Early

When a batched window stops more than the tail threshold before its speech ends, the rest SHALL decode again with fresh detection, within the round limit; an empty window SHALL NOT be resumed. A resumed segment SHALL end inside its window. A held looping tail SHALL decode once more in a confident top-1. A tail that still loops, or is not held, SHALL keep no text, claim no language and be flagged `text_dropped`. A segment SHALL start at its first timestamp.

#### Scenario: A window that switches language mid-way keeps its second part

- **WHEN** a batched window's decode stops at the point where the speech changes language
- **THEN** the rest of the window is decoded in the language detected there
- **AND** the transcript holds both parts in time order

#### Scenario: A one-language window that decodes to its end is not resumed

- **WHEN** a batched window's last segment ends within the tail threshold of its speech end
- **THEN** the window is decoded once

#### Scenario: A resumed segment stays inside its window

- **WHEN** a resumed tail's last segment would end after its window's speech ends
- **THEN** that segment ends where the window's speech ends

#### Scenario: A held looping tail decodes once in its own language

- **WHEN** a resumed tail was held back by the switch rule and its decoded text exceeds `compression_ratio_threshold`
- **THEN** the tail decodes once more in its own top-1 language

#### Scenario: A tail that still loops keeps no text

- **WHEN** a resumed tail's decoded text still exceeds `compression_ratio_threshold` after its allowed re-decode, or a looping tail was not held back
- **THEN** the tail region carries no text and no language
- **AND** `asr_flags` holds the tail region with reason `text_dropped`

#### Scenario: A segment starts at its first timestamp

- **WHEN** a decoded segment's first timestamp token states a time after the window's start and inside the segment
- **THEN** the segment starts at that timestamp rather than at the window's start

### Requirement: Restored Segment Times Skip Removed Speech

When voice-activity restoration leaves a segment's start within the policy's `start_snap_seconds` of the end of a speech interval, a later speech interval exists, and the segment ends after that later interval starts, the segment SHALL start at the later interval's start. The snap distance SHALL be policy data.

#### Scenario: A start before a removed span moves to the next speech interval

- **WHEN** a segment starts within `start_snap_seconds` of the end of one speech interval and ends after the next speech interval starts
- **THEN** the segment starts at the next speech interval's start

#### Scenario: A start away from a removed span is unchanged

- **WHEN** a segment starts more than `start_snap_seconds` before or after the end of a speech interval
- **THEN** the segment keeps its restored start

### Requirement: The ONNX Engine Follows Its Per-Window Switch

The ONNX engine SHALL detect per window when its policy's `decoding.per_window` is true, and once per file when it is false. Both ONNX switches SHALL ship set to false.

#### Scenario: The shipped ONNX policy

- **WHEN** the ONNX engine transcribes a recording under the shipped policy
- **THEN** it detects the language once per file
- **AND** the sidecar records `asr_language_mode: single`

### Requirement: The ONNX Loop Continues After A Single-Timestamp Ending

When the ONNX policy's `decoding.continue_single_timestamp` is true and an ONNX decoding window ends on a single timestamp before the window's end, the transcribe loop SHALL continue from that timestamp, and the next window SHALL detect its own language. When continuing would make no progress, the loop SHALL advance by the whole window.

#### Scenario: A window that stops at a language change keeps its second part

- **WHEN** an ONNX window's decode ends on a single timestamp where the speech changes language
- **THEN** the next window starts at that timestamp and decodes in the language detected there

#### Scenario: A window that makes no progress does not stall the loop

- **WHEN** an ONNX window's decode ends on a single timestamp at the window's start
- **THEN** the loop advances by the whole window

### Requirement: An ONNX Window Starts On Speech

When an ONNX decoding window would start in non-speech, the transcribe loop SHALL start it at the next voice-activity speech onset instead. A window that already opens on speech SHALL start unchanged.

#### Scenario: Noise, then speech inside one window

- **WHEN** an ONNX decoding window would open on noise and the voice-activity filter hears speech later in its span
- **THEN** the window starts at the speech's onset
- **AND** no text is written over the noise

#### Scenario: A window that opens on speech starts unchanged

- **WHEN** an ONNX decoding window opens where the voice-activity filter already hears speech
- **THEN** the window starts where it would have started

### Requirement: Only A Request Pins A Language Or A Mode

The speech stage SHALL read a pin only from `asr_language_requested` for a language code and from `asr_language_mode_requested` for a mode, and only a request SHALL write either field. A sidecar written before `asr_language_mode_requested` existed SHALL pin the multilingual mode when it records `asr_language_mode: multilingual` together with `asr_language_source: requested`.

#### Scenario: A per-window default does not pin

- **WHEN** a sidecar records `asr_language_mode: multilingual` and `asr_language_source: detected`, and the deployment then configures a language
- **THEN** the next run uses the configured language

#### Scenario: An older multilingual request still pins

- **WHEN** a sidecar written before this change records `asr_language_mode: multilingual` and `asr_language_source: requested`
- **THEN** a reprocess with no language or mode decodes per window

### Requirement: The Sidecar Records Which Languages Were Heard

A completed speech sidecar SHALL record `asr_languages`, each detected language's share of the decoded speech seconds, summing to 1. `asr_language` SHALL name the language with the largest share. `asr_language_spans` SHALL list merged time spans per language in recording order, bounded by the policy's span limit, with `asr_language_spans_truncated: true` when cut. A multitrack recording SHALL merge its tracks' shares by speech seconds and its spans by time.

#### Scenario: Two languages are recorded with their shares

- **WHEN** a recording holds more speech in one language than in another
- **THEN** `asr_languages` holds both codes with shares that sum to 1
- **AND** `asr_language` names the code with the larger share
- **AND** `asr_language_spans` places each passage at its time

#### Scenario: A multitrack recording merges its tracks

- **WHEN** two tracks of one recording carry speech in different languages
- **THEN** the sidecar's shares weigh each track by its speech seconds
- **AND** its spans hold both tracks' passages in time order

#### Scenario: A long alternation is cut at the span limit

- **WHEN** a recording alternates languages more often than the policy's span limit allows
- **THEN** `asr_language_spans` holds the limit's number of spans
- **AND** the sidecar records `asr_language_spans_truncated: true`

### Requirement: The Sidecar Flags Doubtful Speech Passages

A completed speech sidecar SHALL record `asr_flags`: `repetition` for a segment over `compression_ratio_threshold`; `language_uncertain` for a window below the language threshold, held by the switch rule, or re-decoded after a held decode repeated; `text_dropped` for a looping tail whose text was dropped. A blank segment SHALL carry no speech seconds, language mass or span. The policy SHALL declare the thresholds and bound. Flags SHALL NOT change the text.

#### Scenario: A repetition loop is flagged

- **WHEN** a decoded segment repeats a phrase until its compression ratio exceeds the policy threshold
- **THEN** `asr_flags` holds that segment's span with reason `repetition`
- **AND** the transcript still holds the segment's text

#### Scenario: A loop spread over short segments is flagged

- **WHEN** a window's kept decode repeats one short line over many segments, so that its joined text exceeds the compression threshold while no single segment does
- **THEN** `asr_flags` holds that window's span with reason `repetition`

#### Scenario: A clean recording has no flags

- **WHEN** no segment exceeds the compression threshold, and every window decodes in its top-1 language with a probability that meets the language threshold
- **THEN** `asr_flags` is an empty list

#### Scenario: A long list of flags is cut at its bound

- **WHEN** a recording has more flagged passages than the policy's bound
- **THEN** `asr_flags` holds the bound's number of entries
- **AND** the sidecar records `asr_flags_truncated: true`

#### Scenario: A segment with no text carries no language span

- **WHEN** a decoded segment's text is blank
- **THEN** it contributes no speech seconds, language mass or entry to `asr_language_spans`

#### Scenario: A dropped tail region is flagged

- **WHEN** a resumed tail still loops and its text is dropped
- **THEN** `asr_flags` holds the tail region with reason `text_dropped`

### Requirement: The Sidecar Flags A Window Whose Slices Disagree

When slices of a window's encoder output, at the policy's slice length, are detected as different languages, each at least at the policy's slice probability, the sidecar SHALL add the window's span to `asr_flags` with reason `language_mixed`. An engine that cannot detect on a slice, or a policy with no slice length, SHALL run no slice detection and record no such flag. The shipped faster-whisper policy has no slice length.

#### Scenario: A window that holds two languages is flagged

- **WHEN** one half of a decoding window is confident speech in one language and the other half in another
- **THEN** `asr_flags` holds that window's span with reason `language_mixed`

#### Scenario: A one-language window is not flagged

- **WHEN** every slice of a window is detected as the same language, or a disagreeing slice is below the slice probability
- **THEN** `asr_flags` holds no `language_mixed` entry for that window

#### Scenario: A policy without a slice length flags no mixed window

- **WHEN** the engine's detection policy declares no slice length
- **THEN** no slice detection runs and `asr_flags` holds no `language_mixed` entry

### Requirement: The Compile Proposal Carries A Speech Source's Facts

For each audio or video Source that a compile proposal names, the proposal SHALL carry the sidecar's `asr_languages`, `asr_language_spans`, `asr_flags` and `asr_language_mode`, as recorded, with the spans and flags cut at a per-Source bound and marked when cut. A Source without these fields SHALL carry none of them, and the proposal SHALL NOT infer them.

#### Scenario: A two-language recording reaches compilation with its languages

- **WHEN** an agent asks for a compile proposal for a speech Source whose sidecar records two languages and one repetition flag
- **THEN** the proposal's entry for that Source carries both languages with their shares, the spans and the flag

#### Scenario: A transcript from before this change

- **WHEN** an agent asks for a compile proposal for a speech Source whose sidecar records only `asr_language`
- **THEN** the proposal's entry carries no `asr_languages`, spans or flags

### Requirement: The Compile Proposal Warns About An Unchecked One-Language Transcript

For a Source that the `single_language_transcript` audit family lists, the compile proposal's entry SHALL carry a warning to check the languages before compiling, with that family's action for the Source.

#### Scenario: An old transcript reaches compilation

- **WHEN** an agent asks for a compile proposal for a speech Source transcribed under the one-language rule and never checked
- **THEN** the proposal's entry warns that the languages need a check before compiling
- **AND** it names the audit family's action for that Source

### Requirement: The Language Check Has A Reference Language

The reference language of a checked reprocess SHALL be the recorded `asr_language`. When none is recorded, it SHALL be the language that the one-language rule forced: the top-1 language of the first window of speech of each checked track.

#### Scenario: An old transcript with no recorded language, written in the wrong language

- **WHEN** a checked reprocess runs over a sidecar that records no `asr_language`
- **AND** the first window of speech detects one language and the rest of the recording, longer than the minimum, detects another
- **THEN** the job decodes the recording per window

### Requirement: A Checked Reprocess Re-Decodes Only Where Another Language Was Heard

A reprocess with `check_languages: true` SHALL first detect each window's language over the engine's windows of its voice-activity speech, without decoding text, and count each window in the language that the switch rule would choose. When no language other than the reference language holds the policy's minimum speech seconds, the job SHALL keep the transcript and record `asr_language_check` with the result, speech model and detection settings. Otherwise it SHALL decode per window.

#### Scenario: A one-language recording keeps its transcript

- **WHEN** a checked reprocess runs over a one-language recording transcribed under the one-language rule
- **THEN** the transcript text is unchanged and no prior extraction page is written
- **AND** the sidecar records `asr_language_check` with the result, the speech model and the detection settings

#### Scenario: A recording that switched language is re-decoded

- **WHEN** a checked reprocess runs over a recording whose later windows hold another language for more than the policy's minimum
- **THEN** the job decodes per window and replaces the transcript
- **AND** the old transcript is kept on a prior extraction page

#### Scenario: One doubtful window does not trigger a re-decode

- **WHEN** a checked reprocess finds one window in another language, holding less speech than the policy's minimum
- **THEN** the job keeps the transcript

#### Scenario: A plain reprocess decodes as before

- **WHEN** a reprocess runs without `check_languages`
- **THEN** the job decodes the recording again without a check

#### Scenario: An engine that reads one language per file

- **WHEN** a checked reprocess runs on an engine that cannot detect per window
- **THEN** the job fails with a next action that names a language code or an engine that detects per window
- **AND** the existing sidecar is left unchanged

#### Scenario: A short passage inside another language's window

- **WHEN** a recording holds a passage in a second language that is shorter than one decoding window and shares it with the first language
- **THEN** the check can miss the passage, which is the same limit as per-window decoding

### Requirement: A Text-Changing Reprocess Leaves A Page History Entry

A reprocess that replaces a Source's extracted text SHALL add a machine-generated `reprocess` entry for the Source to the vault log and SHALL write `extraction_replaced_at` on the sidecar, in the same atomic batch as the new sidecar. It SHALL keep `ingested_into`. After the commit, the media publish SHALL refresh the Source's due-state rows. A publish of supplied transcript text over a completed extraction SHALL do the same.

#### Scenario: The Source's history shows the replacement

- **WHEN** a reprocess replaces a Source's transcript
- **THEN** the Source's page history lists a `reprocess` entry at the time of the write
- **AND** the sidecar records `extraction_replaced_at` with that time

#### Scenario: A kept or first transcript writes no replacement stamp

- **WHEN** a first extraction completes, or a checked reprocess keeps the transcript
- **THEN** the sidecar's `extraction_replaced_at` is unchanged

#### Scenario: A rejected batch leaves no entry

- **WHEN** the reprocess batch is rejected because the sidecar changed
- **THEN** the vault log holds no `reprocess` entry for it

#### Scenario: A reprocess keeps the compiled notes listed

- **WHEN** a reprocess replaces the text of a Source whose `ingested_into` names a note
- **THEN** the Source's `ingested_into` still names that note

## MODIFIED Requirements

### Requirement: Speech Language Follows A Fixed Precedence

The speech stage SHALL choose a transcript's language in this order: a language or mode requested on the call, a language or mode pinned on the sidecar by an earlier request, the configured language (`EVERMATTER_ASR_LANGUAGE`; unset means none), then detection on the recording's speech. A requested, pinned or configured language SHALL replace detection. The stage SHALL accept only a code that the loaded model publishes; another code SHALL fail the job with the supported codes, and the stage MUST NOT fall back to detection.

#### Scenario: A request beats a pin and the configured language

- **WHEN** a sidecar pins one language, the deployment configures another, and a caller requests a third on a reprocess call
- **THEN** the speech stage runs with the requested language
- **AND** the sidecar records the requested language as `asr_language_source: requested`

#### Scenario: A pin beats the configured language

- **WHEN** a sidecar pins a language, the deployment configures another, and the caller requests none
- **THEN** the speech stage runs with the pinned language

#### Scenario: Nothing decides, so speech does

- **WHEN** no request, pin or configured language exists
- **THEN** the engine detects the language on the recording's speech, per window where it can
- **AND** the sidecar records the detected languages and the probability

#### Scenario: An unsupported code fails and does not fall back

- **WHEN** a caller requests a language code that the speech model does not publish
- **THEN** the job fails with a reason that lists the supported codes and names the next action
- **AND** the speech stage does not run with a detected language instead

### Requirement: The Sidecar Records What The Speech Engine Decided

A completed audio or video sidecar SHALL record, with correct YAML types, `asr_language_probability`, `asr_language_source` (`requested`, `configured` or `detected`), `asr_language_mode`, `asr_speech_seconds`, `asr_duration_seconds` and `asr_policy`, plus each pin field that a request supplied. The probability SHALL be the duration-weighted mean detection probability of `asr_language` in the windows of its segments, and null for a requested or configured language. A value the engine did not report SHALL be null or absent, never zero.

#### Scenario: A detected language carries its probability

- **WHEN** the engine detects the language of a completed transcript
- **THEN** the sidecar records `asr_language`, `asr_languages`, a numeric `asr_language_probability` and `asr_language_source: detected`

#### Scenario: A requested language carries no probability

- **WHEN** a transcript runs with a requested language
- **THEN** the sidecar records `asr_language_source: requested`, `asr_language_requested` and a null `asr_language_probability`

#### Scenario: A silent recording claims no language

- **WHEN** the engine finds no speech in a recording
- **THEN** the sidecar records no `asr_language`, no `asr_languages` and no `asr_language_probability`

#### Scenario: The extraction marker keeps its format

- **WHEN** a speech extraction completes under this change
- **THEN** its `extracted_by` marker has the same format as before

### Requirement: A Caller Declares One Language Or Several

A processing or reprocess request SHALL accept one language code, a mode, or neither, and SHALL refuse a language code together with `multilingual: true`. `multilingual: true` SHALL ask for per-window detection, `multilingual: false` SHALL ask for one language detected once, and an omitted mode SHALL mean the default. A declared mode SHALL pin as `asr_language_mode_requested`. The sidecar SHALL record `asr_language_mode` as `single` or `multilingual`.

#### Scenario: Several languages declared at first processing

- **WHEN** a caller processes a new recording with `multilingual: true`
- **THEN** the engine detects the language per decoding window
- **AND** the sidecar records `asr_language_mode: multilingual` and `asr_language_mode_requested: multilingual`

#### Scenario: One language detected once

- **WHEN** a caller processes a new recording with `multilingual: false` and no language code
- **THEN** the engine detects one language for the file and decodes every window in it
- **AND** the sidecar records `asr_language_mode: single`, `asr_language_source: detected` and `asr_language_mode_requested: single`

#### Scenario: Both a language and the multilingual mode

- **WHEN** a request carries a language code and `multilingual: true` together
- **THEN** the request is refused with a reason that names the conflict
- **AND** no job is queued

#### Scenario: A language code with no mode is not a conflict

- **WHEN** a request carries a language code and omits `multilingual`
- **THEN** the job runs with that language

#### Scenario: An engine that reads one language per file

- **WHEN** a caller declares `multilingual: true` and the configured speech engine cannot detect the language per decoding window
- **THEN** the job fails with a next action that names the two ways out: give a language code or use an engine that detects per window
- **AND** the existing sidecar is left unchanged
