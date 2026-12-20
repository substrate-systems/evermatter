## ADDED Requirements

### Requirement: Speech Terms Guide Decoding

A vault SHALL hold its speech terms in the `speech-terms` registry, which ships empty and reads the vault overlay; no term list SHALL be held in code. The faster-whisper stage SHALL pass the terms as hint words in registry order, on the batched and the sequential path, and keep the leading terms when they exceed the hint budget. The sidecar SHALL record `asr_terms` as `applied`, `none` or `unsupported-engine`, with the counts used and dropped.

#### Scenario: A vault with terms

- **WHEN** a vault lists speech terms and faster-whisper decodes a recording
- **THEN** the decode receives the terms as hint words
- **AND** the sidecar records `asr_terms: applied` with the count used

#### Scenario: A vault without terms

- **WHEN** the vault lists no speech terms
- **THEN** the decode runs as before and the sidecar records `asr_terms: none`

#### Scenario: Too many terms

- **WHEN** the terms exceed the engine's hint budget
- **THEN** the leading terms are used, and the sidecar records how many were dropped

#### Scenario: An engine without hint words

- **WHEN** the configured engine is onnx-asr or mlx-whisper and the vault lists terms
- **THEN** the recording decodes as before and the sidecar records `asr_terms: unsupported-engine`

### Requirement: A CUDA Out-Of-Memory Error Recovers In A Fresh Worker

When the batched decode raises a CUDA out-of-memory error, the stage SHALL end the job's worker and requeue the job once with sequential decoding pinned, so the sequential decode runs in a fresh process. A second out-of-memory error SHALL fail the job with a reason that names the device's memory. The job SHALL keep its identity across the requeue.

#### Scenario: The batched decode runs out of memory

- **WHEN** the batched decode raises a CUDA out-of-memory error
- **THEN** the job is requeued once with sequential decoding pinned, and a new worker decodes it
- **AND** the sidecar records `asr_decoding: sequential`

#### Scenario: The sequential decode also runs out of memory

- **WHEN** the requeued sequential decode raises a CUDA out-of-memory error
- **THEN** the job fails with a reason that names the device's memory, and it is not requeued again

### Requirement: A Word At A Window Boundary Is Stored Once

When two consecutive windows both hold a word whose timestamps overlap their boundary, the merged transcript SHALL hold that word once, at the occurrence with the earlier end.

#### Scenario: A word cut by the window boundary

- **WHEN** a word's timestamps overlap the boundary and both windows return it
- **THEN** the transcript holds the word once

### Requirement: A Changed Token Set Does Not Fail Transcription

When the engine's tokens do not pass the check that resuming a window needs, the stage SHALL decode without resuming windows, record `asr_resume: unavailable` in the sidecar, and finish the transcript.

#### Scenario: A faster-whisper release changes its tokens

- **WHEN** the token check for resuming windows fails
- **THEN** the recording is transcribed without resumption
- **AND** the sidecar records `asr_resume: unavailable`
