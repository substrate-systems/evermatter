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

With no request and no list, the speech stage SHALL take candidate terms from a name catalogue: vocabulary terms and a channel prior of the Entities that notes compiled from earlier Sources of the same family tag or project link. The catalogue SHALL leave out an Entity marked `name_mentions: skip`. While `speech.hints.layers.channel` is on, the prior SHALL rank after matching vocabularies and before vocabularies without `match`. An Entity SHALL reach a prompt only through the channel prior.

#### Scenario: A name learned while compiling one recording

- **WHEN** `speech.hints.layers.channel` is on and a note compiled from a recording of one channel links a new Entity
- **THEN** the next recording of that channel decodes with that Entity's title as a candidate term

### Requirement: Names Other People Read Stay Out Of The Prompt

The speech stage SHALL withhold from every prompt a catalogue name whose page, vocabulary row or linking note has other readers than the recording, and SHALL count the withheld names in `asr_hints_withheld`. The serving process SHALL rebuild the affected catalogue entries when a collection, an Entity page or alias, a note's links or the disclosure policy changes.

#### Scenario: A page moves into a restricted scope

- **WHEN** an Entity page used by the catalogue moves into a scope that the recording's readers cannot read
- **THEN** the next recording decoded after the move does not receive that Entity's name

### Requirement: Applied Terms Record Their Source

`asr_hints` SHALL record each applied term with its source (`recording`, `vocabulary` or `channel`) and the page or collection it came from. The compile proposal for a speech Source SHALL show the applied terms and their sources.

#### Scenario: The compiling agent sees the expected names

- **WHEN** an agent asks for the compile proposal of a recording decoded with catalogue names
- **THEN** the proposal lists the applied names and where each came from

#### Scenario: A name withheld for its readers

- **WHEN** a catalogue name's Entity page has other readers than the recording
- **THEN** the name enters no prompt for that recording
- **AND** the sidecar counts it in `asr_hints_withheld`

### Requirement: Each Candidate Layer Switches Off Alone

The hints policy SHALL carry one on/off value per candidate layer under `speech.hints.layers` (`recording`, `vocabulary_scoped`, `channel`, `vocabulary_unscoped`), each on by default except `channel` (ships off pending a recurring-names evaluation); the vocabulary layers split on `match` presence so one kind's failure switches it off alone. Claim-time resolution and the name catalogue SHALL skip a layer that is off: none of its terms reaches a prompt and none of its names counts as withheld.

#### Scenario: A recording's own terms off

- **WHEN** `speech.hints.layers.recording` is off and a recording declares `speech_hints`
- **THEN** the sidecar keeps the declaration
- **AND** the decode receives none of the declared terms

#### Scenario: Scoped vocabularies off

- **WHEN** `speech.hints.layers.vocabulary_scoped` is off and a `match`-scoped vocabulary declares `speech_hints`
- **THEN** the decode receives none of that vocabulary's terms
- **AND** an unscoped vocabulary's terms still reach the decode
- **AND** no name of the scoped vocabulary counts as withheld

#### Scenario: Unscoped vocabularies off

- **WHEN** `speech.hints.layers.vocabulary_unscoped` is off and a vocabulary without `match` declares `speech_hints`
- **THEN** the decode receives none of that vocabulary's terms
- **AND** a matching `match`-scoped vocabulary's terms still reach the decode
- **AND** no name of the unscoped vocabulary counts as withheld

#### Scenario: The channel prior off

- **WHEN** `speech.hints.layers.channel` is off and a note of the recording's channel links an Entity
- **THEN** the decode receives no Entity title from the prior

### Requirement: An Off Layer Is Recorded And Its Reply Says So

The sidecar SHALL record the layers a decode ran without in `asr_hints_layers_off`. A reply to a call that used an off layer SHALL say the written value is kept and which route still works.

#### Scenario: The decode records the off layers

- **WHEN** a decode runs with `speech.hints.layers.vocabulary_scoped` and `speech.hints.layers.channel` off
- **THEN** the sidecar records `asr_hints_layers_off: [vocabulary_scoped, channel]`

#### Scenario: A write into a vocabulary while its kind is off

- **WHEN** `speech.hints.layers.vocabulary_unscoped` is off and an agent adds a name to a declared vocabulary that applies to every recording
- **THEN** the vocabulary keeps the name
- **AND** the reply says the speech engine does not use vocabularies that apply to every recording yet
- **AND** a write to a `match`-scoped vocabulary carries no off-layer note
