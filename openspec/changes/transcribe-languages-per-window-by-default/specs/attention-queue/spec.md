## ADDED Requirements

### Requirement: One-language speech transcripts are an audit family

The audit SHALL offer a `single_language_transcript` family, out of the default attention union. It SHALL list each completed speech Source whose sidecar records a detected language with a `single` or absent mode, or no `asr_language_source`. It SHALL skip a sidecar with no speech, or with an `asr_language_check` that passed under the current speech model and detection settings. A finding SHALL name the language, speech seconds and `ingested_into` notes.

#### Scenario: A transcript from the one-language rule is listed

- **WHEN** a speech sidecar records `asr_language_source: detected` and `asr_language_mode: single`
- **THEN** the audit lists it as a `single_language_transcript` finding

#### Scenario: A sidecar from before the language source is listed

- **WHEN** a completed speech sidecar records speech and no `asr_language_source`
- **THEN** the audit lists it as a `single_language_transcript` finding

#### Scenario: A new speech model reopens a checked Source

- **WHEN** a Source's `asr_language_check` passed and the deployment then changes its speech model or detection settings
- **THEN** the audit lists the Source again

#### Scenario: A requested language is the owner's choice

- **WHEN** a speech sidecar records `asr_language_source: requested`
- **THEN** the family does not list it

#### Scenario: A passed check clears the finding

- **WHEN** a reprocess keeps a transcript because every window matched its recorded language
- **THEN** the family no longer lists that Source

#### Scenario: A changed sidecar reopens a dismissed finding

- **WHEN** a `single_language_transcript` finding is dismissed and the Source's content then changes
- **THEN** the finding's fingerprint changes and the finding is open again

#### Scenario: Default attention stays unchanged

- **WHEN** `attention` is called without a category filter
- **THEN** no `single_language_transcript` item is surfaced

### Requirement: A one-language transcript finding names its engine's way out

A `single_language_transcript` finding SHALL propose a reprocess with `check_languages: true` when the transcript came from an engine that detects per window. For an mlx-whisper transcript it SHALL propose a language code or a reprocess on an engine that detects per window. For a transcript attached from another machine it SHALL propose a re-run on that machine and a new attach.

#### Scenario: A faster-whisper transcript is offered the checked reprocess

- **WHEN** the audit lists a transcript that faster-whisper made under the one-language rule
- **THEN** the finding proposes a reprocess with `check_languages: true`

#### Scenario: An attached transcript is sent back to its machine

- **WHEN** the audit lists a transcript that was attached from another machine
- **THEN** the finding proposes re-running it on that machine and attaching the result again

### Requirement: A note compiled from replaced text is outdated

A live page that is named in a Source's `ingested_into` and cites the Source SHALL be `outdated` when its `updated` stamp is older than the Source's `extraction_replaced_at`. A bare date SHALL count as older than any stamp on the same day. A finding that lists an `outdated` page SHALL propose revising that page in place against the Source's current text, and SHALL NOT propose a new note.

#### Scenario: A reprocess flags the note compiled from the old text

- **WHEN** a live note cites a Source, and a later reprocess replaces the Source's text
- **THEN** the Source is an `unprocessed_source` finding that lists the note with reason `outdated`
- **AND** the finding proposes revising that note in place

#### Scenario: Revising the note clears the finding

- **WHEN** an agent edits the outdated note after the reprocess
- **THEN** the note's `updated` stamp is newer than the Source's `extraction_replaced_at`
- **AND** the Source leaves the family without a reconcile run

#### Scenario: A replacement without a stamp flags nothing

- **WHEN** a Source has a prior extraction page and no `extraction_replaced_at`
- **THEN** none of its notes is `outdated`

#### Scenario: A note compiled after the reprocess is current

- **WHEN** a note is created from a Source after the Source's text was replaced
- **THEN** the note is not `outdated`

### Requirement: Each uncovered derivative carries one reason

An `unprocessed_source` finding SHALL list each derivative that fails the coverage rule with one reason: `pending`, `retired`, `missing`, `claim_unresolved` or `outdated`. The finding's fingerprint SHALL cover the Source's content hash and each derivative's reference, status class, claim result and reason.

#### Scenario: A reprocessed Source names its outdated note

- **WHEN** a Source's only live note was compiled before the Source's last reprocess
- **THEN** the finding lists that note with reason `outdated`
- **AND** the finding's fingerprint differs from the one it had before the reprocess

## MODIFIED Requirements

### Requirement: Source coverage requires a live derivative

The `unprocessed_source` family SHALL select Sources by the note-type registry's `source` role, except a Source whose status class is `superseded`. A Source SHALL count as compiled only when a page in its `ingested_into` exists, is not a Source or Evidence page, has a `live` status class and cites the Source in its `sources:` claim as resolved by source closure, and no such page is `outdated`. Every other selected Source SHALL remain in the family. The rule SHALL branch only on the registry's `class` and `role`.

#### Scenario: A draft derivative keeps its Source outstanding

- **WHEN** a draft note cites a Source and the Source's `ingested_into` names that note
- **THEN** the Source remains an `unprocessed_source` finding that lists the note with reason `pending`

#### Scenario: A stale back-reference does not count

- **WHEN** a Source's `ingested_into` names a page that no longer exists
- **THEN** the Source remains a finding that lists the name with reason `missing`

#### Scenario: A changed derivative state resurfaces a dismissed finding

- **WHEN** an `unprocessed_source` finding is dismissed and its derivative later changes from draft to retired
- **THEN** the fingerprint changes and the finding is open again

#### Scenario: Promoting the draft completes the Source

- **WHEN** a draft note that the Source's `ingested_into` names changes to a status whose class is `live`, and its claim still resolves
- **THEN** the Source leaves the family

#### Scenario: A replaced extraction is not backlog

- **WHEN** a Source page has a status of the superseded class and no note compiles it
- **THEN** the `unprocessed_source` audit does not list it

#### Scenario: A live Source still waits for compilation

- **WHEN** a Source page has a live status and no note compiles it
- **THEN** the `unprocessed_source` audit lists it as before

#### Scenario: An outdated note keeps its Source outstanding

- **WHEN** a Source has one live note compiled after its last reprocess and one live note compiled before it
- **THEN** the Source remains a finding that lists the older note with reason `outdated`
