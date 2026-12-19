## ADDED Requirements

### Requirement: Batched Decoding Leaves No Detected Speech Unread In Silence

After a batched pass, the speech stage SHALL read again each window end without text that is longer than `min_unread_seconds`, for at most `max_passes` passes, and SHALL store no line twice. A stretch that still has no text SHALL carry the line `(part not transcribed)` at its time. The sidecar SHALL record the count of these lines as `asr_unread_stretches`, and SHALL omit it where the engine does not measure it.

#### Scenario: The model stops before the end of a window

- **WHEN** the model ends a window's text at a timestamp before the window's end, and the next read gives the rest
- **THEN** the transcript holds both parts once, in time order, at their times in the recording
- **AND** the sidecar records `asr_unread_stretches: 0`

#### Scenario: A declared language

- **WHEN** a window of a recording under a declared set of languages has an unread end
- **THEN** the stage reads that end in the language of its window

#### Scenario: Speech that never gives text

- **WHEN** a further read of a stretch gives no text, or gives text that the engine's own thresholds call silence or a loop
- **THEN** the transcript holds one `(part not transcribed)` line at the time of that stretch
- **AND** the sidecar counts it in `asr_unread_stretches`

#### Scenario: A further pass runs out of GPU memory

- **WHEN** a pass over the unread ends raises a CUDA out-of-memory error
- **THEN** the stage keeps the text of the earlier passes and reads only those ends sequentially
- **AND** the sidecar records `asr_decoding: sequential`
