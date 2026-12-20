## MODIFIED Requirements

### Requirement: GPU Speech Decoding Runs Batched With Timestamped Lines

On CUDA, the local speech stage SHALL decode through the engine's batched pipeline with the batch size and options in `media_models.json`, keeping segment timestamps so each line covers a citable span; on CPU it SHALL decode sequentially. When the batched pipeline runs out of CUDA memory before its first segment, the stage SHALL decode that file, or that language's clips under a set, sequentially. The sidecar SHALL record the policy revision and `asr_decoding`: `sequential` when any part decoded sequentially, else `batched`.

#### Scenario: A GPU run decodes batched

- **WHEN** the speech stage processes a recording on CUDA
- **THEN** it decodes with the batched pipeline and the declared batch size
- **AND** the transcript lines carry segment timestamps, not one line per decoding window
- **AND** the sidecar records `asr_decoding: batched`

#### Scenario: A GPU too small for the batch size

- **WHEN** the batched pipeline raises a CUDA out-of-memory error before it yields its first segment
- **THEN** the stage decodes the file sequentially with the declared sequential options
- **AND** the sidecar records `asr_decoding: sequential`

#### Scenario: A GPU too small for one language of a declared set

- **WHEN** a recording under a declared set switches, and the batched decode of one language's clips runs out of CUDA memory before its first segment
- **THEN** that language's clips decode sequentially and the other languages stay batched
- **AND** the sidecar records `asr_decoding: sequential`

#### Scenario: A CPU run stays sequential

- **WHEN** the speech stage processes a recording on CPU
- **THEN** it decodes sequentially with the declared sequential options
- **AND** the sidecar records `asr_decoding: sequential`

### Requirement: A Caller Declares One Language Or Several

A request SHALL carry at most one of `language` (one code), `languages` (a set) and the multilingual mode, and SHALL refuse two of them or a list in `language`. A declaration SHALL follow the requested language's precedence and pin on the sidecar. The bare multilingual mode SHALL detect per decoding window. The sidecar SHALL record `asr_language_mode` as `single` or `multilingual`.

#### Scenario: Several languages declared at first processing

- **WHEN** a caller processes a new recording with `languages` holding Spanish and German
- **THEN** the speech stage detects languages within that set
- **AND** the sidecar records `asr_language_mode: multilingual`, `asr_language_source: requested` and `asr_language_requested` with both codes

#### Scenario: Both a language and the multilingual mode

- **WHEN** a request carries two of a language code, a set of codes and the multilingual mode
- **THEN** the request is refused with a reason that names the conflict
- **AND** no job is queued

#### Scenario: A list in the language field

- **WHEN** a request's `language` holds several codes separated by commas
- **THEN** the request is refused with a reason that names `languages`
- **AND** no job is queued

#### Scenario: The multilingual mode without a set

- **WHEN** a caller declares the bare multilingual mode
- **THEN** the engine detects the language per decoding window, as before this change, whatever the deployment's language
- **AND** the sidecar records `asr_language_mode: multilingual` and `asr_language_source: requested`

#### Scenario: A set on an engine that reads one language per file

- **WHEN** a caller declares a set and the configured speech engine reads one language per file
- **THEN** the request is refused with a reason that names the two ways out: give one language code or use the faster-whisper engine
- **AND** no job is queued

#### Scenario: An engine that reads one language per file

- **WHEN** a job runs with the multilingual mode or a pinned set on an engine that reads one language per file
- **THEN** the job fails with a next action that names the two ways out: give one language code or use the faster-whisper engine
- **AND** the existing sidecar is left unchanged

## ADDED Requirements

### Requirement: A Recording In A Declared Set Is Decoded Per Language

With a requested or pinned set of two or more codes, the faster-whisper stage SHALL detect, within the set, each window long enough to vote, and SHALL switch language only on the policy's lead. It SHALL decode each run forced to its language, or the whole recording as before when nothing switches, and never in a language outside the set. Without a set, it SHALL decode as before.

#### Scenario: A recording that switches between two declared languages

- **WHEN** a recording holds long stretches of speech in Spanish and German and the request declares both
- **THEN** each stretch from a window that gives its language the switch lead to the next such window is transcribed in that language
- **AND** speech before the first window with a clear lead takes that window's language
- **AND** speech after a switch takes the earlier language until a window gives the new language the lead

#### Scenario: A short or unsure window does not switch the language

- **WHEN** a window inside an Spanish stretch is shorter than `min_vote_seconds`, or German leads it over Spanish by less than `switch_margin`
- **THEN** the window keeps the Spanish of the stretch around it

#### Scenario: A recording in one language of the set

- **WHEN** no voting window of an Spanish recording gives German the switch lead over Spanish
- **THEN** the recording decodes on the path it used before this change, forced to Spanish
- **AND** `asr_languages` gives German no seconds

#### Scenario: A recording of only short phrases

- **WHEN** no speech window of a recording under the set Spanish and German is long enough to vote
- **THEN** the stage detects every window and forces the code of the set with the most probability-weighted seconds
- **AND** no language outside the set decodes the recording

#### Scenario: A recording with no speech

- **WHEN** voice-activity detection finds no speech in a recording under the set Spanish and German
- **THEN** the stage decodes it forced to the set's first code
- **AND** `asr_languages` gives every code of the set zero seconds

#### Scenario: A deployment value with several codes

- **WHEN** `EVERMATTER_ASR_LANGUAGE` holds several codes separated by commas and a request declares nothing
- **THEN** no detection pass runs and the job fails as for any code the model does not publish

#### Scenario: No set declared

- **WHEN** no request or pin declares a set, as for a new upload, a drop or a sync
- **THEN** the stage decodes as it did before this change and runs no detection pass

#### Scenario: A policy whose runs exceed the engine's window

- **WHEN** the decoding policy sets a longest run over 30 seconds
- **THEN** the policy is rejected when it loads, with a reason that names the bound

### Requirement: A Declared Set Records Its Languages On The Sidecar

For a set, the sidecar SHALL record `asr_language_requested` (its codes), `asr_languages` (seconds per code from the detection windows, zero where none), `asr_speech_seconds` (their sum), `asr_language` (the code with the most seconds), a null `asr_language_probability`, `asr_language_rule` and `asr_voting_windows`. Several tracks SHALL sum the seconds and the votes and list each distinct rule once, in track order.

#### Scenario: A declared set records its seconds per language

- **WHEN** a transcript runs with a requested set of Spanish and German
- **THEN** the sidecar records `asr_languages` with both codes and their seconds from the detection windows, on a recording that switches and on one that does not
- **AND** `asr_language_probability` is null
- **AND** the sidecar records `asr_voting_windows` and `asr_language_rule` as one of `lead`, `most_often_ahead`, `likeliest` and `none`
