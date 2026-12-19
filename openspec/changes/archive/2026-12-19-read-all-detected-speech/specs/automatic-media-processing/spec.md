## ADDED Requirements

### Requirement: Batched Decoding Reads On Where The Model Leaves A Window Open

The speech stage SHALL read again, from its last finished line, each batched window that the model left open, for at most `max_passes` reads. It SHALL neither read again nor mark the rest of a window that the model closed. A stretch that gives no sure text SHALL carry the line `(part not transcribed)` at its time. The sidecar SHALL record the count of these lines in the transcript as `asr_unread_stretches`, and SHALL omit it where the engine does not measure it.

#### Scenario: The model stops before the end of a window

- **WHEN** the model writes a timestamp or text after its last finished line, so the window is open, and the next read gives the rest
- **THEN** the transcript holds both parts once, in time order, at their times in the recording
- **AND** the sidecar records `asr_unread_stretches: 0`

#### Scenario: The model closes a window before its end

- **WHEN** the model writes nothing after the last finished line of a window, and that line ends before the window does
- **THEN** the stage does not read the rest of that window again
- **AND** the transcript holds no `(part not transcribed)` line for it

#### Scenario: An open end without room for a word

- **WHEN** an open end is no longer than the audio that the voice-activity detection keeps after speech
- **THEN** the stage neither reads it again nor marks it

#### Scenario: A further read is not sure

- **WHEN** a further read of a stretch gives no text, or its silence probability exceeds the engine's `no_speech_threshold`, or the last read leaves the stretch open
- **THEN** the transcript holds one `(part not transcribed)` line at the time of that stretch, and no text that the engine doubts
- **AND** the sidecar counts it in `asr_unread_stretches`

#### Scenario: A declared language

- **WHEN** the model leaves a window open in a recording under a declared set of languages
- **THEN** the stage reads the rest in the language of its window

#### Scenario: Declared tracks

- **WHEN** a recording declares its tracks, and a mark falls in a stretch where another track is dominant
- **THEN** the transcript leaves that mark out
- **AND** `asr_unread_stretches` counts only the marks that the transcript holds
