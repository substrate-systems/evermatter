## ADDED Requirements

### Requirement: Transcript Reads Carry The Vault's Speech Terms

A vault SHALL hold its speech terms in the `speech-terms` registry, never in code, and speech decoding SHALL NOT receive them. A page read, a search or a video window read that returns a recording's transcript text SHALL carry once, for an unrestricted caller, a labelled `speech_terms` field: the leading whole terms within a character cap, or `unchecked` with no terms if the overlay cannot be read or is invalid. No result without a recording's transcript text SHALL carry the field.

#### Scenario: A transcript is read in a vault with terms

- **WHEN** a vault lists speech terms and its owner reads a recording's page, or searches and a hit returns a recording's transcript text
- **THEN** the result carries `speech_terms` with a label and the terms in registry order
- **AND** a search reply carries the field once, not on each hit
- **AND** the stored transcript keeps the text that the engine decoded

#### Scenario: A result without transcript text

- **WHEN** a read or a search returns no recording's transcript text
- **THEN** the result carries no `speech_terms`

#### Scenario: A vault without terms

- **WHEN** the vault lists no speech terms, and its overlay is absent or valid
- **THEN** no result carries `speech_terms`

#### Scenario: An overlay that cannot be read or is invalid

- **WHEN** the speech-terms overlay is malformed YAML, too large to read, or holds an entry that fails validation
- **AND** an unrestricted caller reads or finds a recording's transcript
- **THEN** the result carries `speech_terms` with `unchecked` and no terms, never the shipped pack's empty list

#### Scenario: The read engine is on

- **WHEN** the read engine answers for the owner, and the vault lists speech terms or its list cannot be read
- **THEN** the engine still answers a read of a recording's page and a search that finds it
- **AND** both replies are the same as Python's, with `speech_terms`

#### Scenario: A recall quotes a recording

- **WHEN** a recall quotes lines of a recording's transcript on a lead
- **THEN** the reply carries no `speech_terms`
- **AND** a page read of the passage's `read_ref` carries them

#### Scenario: Too many terms

- **WHEN** the terms pass the character cap
- **THEN** the field holds only the leading terms that fit whole, and no term is cut in half
- **AND** the field counts the terms left out and says how to list them all

#### Scenario: A restricted caller

- **WHEN** a caller from whom anything could be withheld reads a recording's transcript
- **THEN** the result carries no `speech_terms`

## MODIFIED Requirements

### Requirement: GPU Speech Decoding Runs Batched With Timestamped Lines

On CUDA the speech stage SHALL decode batched with `media_models.json`'s batch size and options, with segment timestamps so each line is a citable span; on CPU, sequentially. A CUDA out-of-memory error in any batched stage SHALL pin the job to unbatched stages and end the media child with its protocol status. A second one SHALL run an automatic job on CPU and defer a pinned CUDA job as a visible GPU wait. The sidecar SHALL record the policy revision, `asr_decoding`, and `asr_decoding_reason`.

#### Scenario: A GPU run decodes batched

- **WHEN** the speech stage processes a recording on CUDA
- **THEN** it decodes with the batched pipeline and the declared batch size
- **AND** the transcript lines carry segment timestamps, not one line per decoding window
- **AND** the sidecar records `asr_decoding: batched`

#### Scenario: A GPU too small for the batch size

- **WHEN** the batched pipeline raises a CUDA out-of-memory error
- **THEN** the job keeps its identity, no attempt is counted, and a new media child decodes it sequentially from a fresh device context
- **AND** the sidecar records `asr_decoding: sequential` and `asr_decoding_reason: out-of-memory`

#### Scenario: A CPU run stays sequential

- **WHEN** the speech stage processes a recording on CPU
- **THEN** it decodes sequentially with the declared sequential options
- **AND** the sidecar records `asr_decoding: sequential`

#### Scenario: Language detection runs out of memory

- **WHEN** batched language detection raises a CUDA out-of-memory error
- **THEN** the job takes the same path as a batched decode that runs out of memory
- **AND** the next child detects the language with `detection_batch_cpu`

#### Scenario: The sequential decode also runs out of memory

- **WHEN** the pinned job raises a CUDA out-of-memory error again, in decoding or in language detection
- **THEN** automatic mode runs the job on the CPU, so its out-of-memory loop ends within two attempts
- **AND** an explicitly pinned CUDA device keeps the job pending as for a busy GPU, with `gpu_wait` carrying the out-of-memory reason
- **AND** a child starts for the job again only when the probe reads more free GPU memory than it read before the failed attempt loaded its model, by at least `EVERMATTER_GPU_MIN_FREE_GB`
- **AND** the other recordings are transcribed meanwhile
- **AND** the job fails when that amount is more than the whole GPU has, and its page names the reason and the next action

### Requirement: Batched Decoding Reads On Where The Model Leaves A Window Open

The speech stage SHALL read again, from its last finished line, each batched window that the model left open, for at most `max_passes` reads, and SHALL neither read again nor mark the rest of a window that the model closed. A stretch without sure text SHALL carry `(part not transcribed)` at its time, counted in `asr_unread_stretches` where the engine measures it. When the tokens fail the check that reading on needs, the stage SHALL decode the file sequentially.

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

#### Scenario: The tokens fail the check for reading on

- **WHEN** the engine's tokens do not pass the check that reading on in a window needs
- **THEN** the stage decodes the file sequentially and finishes the transcript
- **AND** the sidecar records `asr_decoding: sequential` and `asr_decoding_reason: token-check`
