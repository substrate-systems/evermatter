## ADDED Requirements

### Requirement: Speech Decoding Takes Ranked Vocabulary Hints

The speech stage SHALL decode with the terms that apply to the recording, in this order: the sidecar's `speech_hints` terms; then the terms of each speech vocabulary whose `match` holds for the recording's sidecar; then the terms of each speech vocabulary without `match`. Within a vocabulary the newest row SHALL come first.

#### Scenario: Recording terms come before vocabulary terms

- **WHEN** a recording declares the hint "Vantor" and a vocabulary without `match` holds "Kestrel Labs"
- **AND** the budget holds only one of them
- **THEN** the decode applies "Vantor"
- **AND** the sidecar records one dropped term

#### Scenario: A vocabulary that follows a channel

- **WHEN** a vocabulary declares `match: {tags: [field-recorder]}`
- **AND** one recording's sidecar carries the family tag `field-recorder` and another does not
- **THEN** only the first recording decodes with that vocabulary's terms

### Requirement: Terms Are Resolved When The Job Is Claimed

The worker SHALL resolve a recording's terms when it claims the job, from the sidecar's declaration and from a vocabulary snapshot. The serving process SHALL rebuild the snapshot when it starts and whenever any collection's version changes. The snapshot builder SHALL skip invalid term rows and count them, and the media status SHALL show that count.

#### Scenario: A term added during an import

- **WHEN** an agent adds a term to a vocabulary while an import's recordings wait to be transcribed
- **THEN** every recording of that import claimed after the write decodes with the term

### Requirement: Each Engine Packs Whole Terms Into Its Budget

Each engine SHALL pack whole terms, in candidate order, into its policy's `speech.hints.max_tokens`, counted with its own tokenizer, and SHALL never cut a term. Policy load SHALL refuse a budget that leaves the decoder fewer than 224 tokens to generate. With no applicable term, or with a budget of 0, the decode SHALL be the same as without hints.

#### Scenario: No applicable term

- **WHEN** no declaration and no vocabulary applies to a recording
- **THEN** the decode prompt is the same as before this change
- **AND** the sidecar records `asr_hints_state: none`

#### Scenario: A budget that crowds out generation

- **WHEN** an engine policy sets a hints budget that leaves fewer than 224 tokens to generate
- **THEN** the policy is refused at load with a reason that names the budget

### Requirement: The Sidecar Records The Hints Used

A speech extraction SHALL record `asr_hints` (the applied terms in order), `asr_hints_dropped`, `asr_hints_state` (`applied`, `none`, `disabled`, `unsupported` or `vocabulary_unreadable`) and `asr_hints_vocabulary` (a digest of the vocabulary versions read). These SHALL be extraction facts that move to the prior page on a reprocess. A vocabulary snapshot that cannot be read SHALL NOT stop transcription.

#### Scenario: An engine without hints

- **WHEN** mlx-whisper transcribes a recording with applicable terms
- **THEN** the sidecar records `asr_hints_state: unsupported`
- **AND** `asr_hints` is empty

#### Scenario: An unreadable snapshot

- **WHEN** the vocabulary snapshot cannot be read when a job is claimed
- **THEN** the job decodes with the recording's own terms
- **AND** the sidecar records `asr_hints_state: vocabulary_unreadable`

### Requirement: Hints Do Not Change Main Window Languages

Hints SHALL NOT enter language detection on any engine, including the language check of a checked reprocess. On the batched faster-whisper path, the main windows and their detected languages SHALL be the same with and without hints. A continuation window starts at a decoded timestamp and MAY differ.

#### Scenario: A bilingual recording with hints in one language

- **WHEN** a recording that switches between two languages is decoded on the batched path with hints in one of them
- **THEN** each main window's detected language equals its detected language without hints

### Requirement: Recording Hints Persist Across Reprocessing

The sidecar's `speech_hints` declaration SHALL survive a reprocess and new bytes. A request with `hints` SHALL replace it, `hints: []` SHALL clear it, and a request without `hints` SHALL keep it.

#### Scenario: A reprocess without hints keeps the declaration

- **WHEN** a recording was processed with `hints: ["Vantor"]`
- **AND** a later reprocess omits `hints`
- **THEN** the reprocess decodes with "Vantor"

### Requirement: The Vault's Names Are Hints By Default

With no request and no list, the speech stage SHALL take candidate terms from a name catalogue that the serving process keeps: vocabulary terms, Entity titles and aliases, and a channel prior of the Entities that notes compiled from earlier Sources of the same family tag or project link. The catalogue SHALL leave out an Entity marked `name_mentions: skip`. The channel prior SHALL come after matching vocabularies and before vocabularies without `match`.

#### Scenario: A name learned while compiling one recording

- **WHEN** a note compiled from a recording of one channel links a new Entity
- **THEN** the next recording of that channel decodes with that Entity's title as a candidate term

### Requirement: A Targeted Second Decode

After the first decode, the worker SHALL decode again only the windows where a catalogue name that fits the recording is likely missing, in the language the first decode chose for each window, inside the same job, and SHALL publish once. It SHALL skip the second decode when no candidate survives or no window is flagged.

#### Scenario: A misheard name in one window

- **WHEN** the first decode writes a misheard form of a catalogue name in one window of a long recording
- **THEN** only that window is decoded again with the name as a hint
- **AND** the published transcript holds the name in a span flagged `hinted_name`

#### Scenario: Nothing to fix

- **WHEN** the first decode already spells every candidate name, or no window is flagged
- **THEN** no window is decoded a second time

### Requirement: A Second Decode Is Kept Only When It Adds A Name

The worker SHALL keep a second decode only when it adds a candidate name and changes little else, and SHALL flag the spans it kept as `hinted_name`. A candidate whose page has other readers than the recording SHALL NOT be used.

#### Scenario: A second decode that changes too much

- **WHEN** a second decode adds a candidate name but rewrites most of the window
- **THEN** the worker keeps the first decode of that window

### Requirement: Applied Terms Record Their Source

`asr_hints` SHALL record each applied term with its source (`recording`, `vocabulary`, `channel` or `retrieved`) and the page or collection it came from, and the counts of windows decoded again and kept. The compile proposal for a speech Source SHALL show the `hinted_name` spans.

#### Scenario: The compiling agent sees a hinted name

- **WHEN** an agent asks for the compile proposal of a recording whose transcript holds a `hinted_name` span
- **THEN** the proposal shows that span and the term's source
