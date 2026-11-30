## ADDED Requirements

### Requirement: An Argument Refusal Names Every Problem At Once

A typed tool's argument refusal SHALL name every missing required field, every unknown field and the first other error of each remaining field in one reply, in the tool's own field names. The code SHALL be `MISSING_ARGUMENT` when fields are only missing, else `INVALID_ARGUMENT`. `retry` SHALL be absent unless the moved call validates against the tool's model, which means the move also supplies every missing required value.

#### Scenario: A call missing every required field
- **WHEN** a client calls add_record with no arguments
- **THEN** one refusal names every required field of add_record
- **AND** the refusal carries no `retry`

#### Scenario: Missing and unknown fields in one call
- **WHEN** a client calls edit_record with one unknown field and two required fields absent
- **THEN** one refusal names the unknown field and both missing fields

### Requirement: A Typed Tool Refusal Is An Exception To Two Minimal-Reply Rules

A typed tool's argument refusal SHALL name every missing required field, not "at most three, then N more" as the unarchived `return-minimal-agent-replies` delta requires: the agent needs each one to fix the call in one retry. It SHALL carry its retry as typed-tool arguments in `retry.arguments`, not spelled through `capabilities.active_spell_call`: the typed tool's own fields cannot be spelled through the grouped-command seam. It lists at most eight problems of each kind.

#### Scenario: A tool with four required fields
- **WHEN** a client calls supersede_note with no arguments
- **THEN** one refusal names all four required fields, the most that any typed tool declares
- **AND** the refusal does not end with "and N more"

### Requirement: Another Tool's Exact Field Name Answers A Misplaced Field

When other typed tools declare the exact name of an unknown field, the refusal SHALL name them, at most three and then "and N more", and SHALL list no `candidates` of this tool, because the tool answers the question. It SHALL never drop a named tool silently. The pointer SHALL be decided from declared field names only: the type or meaning of the caller's value SHALL NOT pick a field or a tool, and no word list or pattern SHALL decide what a name meant.

#### Scenario: A text query on query_records
- **WHEN** a client calls query_records with a text `query`
- **THEN** the refusal names search_memory
- **AND** the refusal lists no `candidates`

#### Scenario: A note that other typed tools take
- **WHEN** a client calls edit_record with an unknown `note` and without `why`
- **THEN** the refusal names add_observation, edit_note and supersede_note with a plural verb
- **AND** the refusal carries no `candidates` and no `retry`

#### Scenario: A field that more than three typed tools declare
- **WHEN** a client calls edit_record with an unknown `limit`, which four typed tools declare
- **THEN** the refusal names three of them and then "and 1 more"
- **AND** the refusal drops none of them silently

### Requirement: A Misplaced Field Gets Its Close Spellings As Candidates

When no other typed tool declares the name of an unknown field, the refusal SHALL list as `candidates` the close spelling matches of the name among this tool's own declared field names, at most three, best first. With no close match it lists the first five declared field names. The names are a closed set that the schema fixes, so no type, meaning or word list decides the candidates.

#### Scenario: A misspelled field gets its close match first
- **WHEN** a client calls add_record with `sensitvity` holding text and without `why`
- **THEN** `candidates` lists `sensitivity` first
- **AND** `candidates` lists no field of add_record only because it takes text

### Requirement: A Retry Moves A Value Only Under A Close Spelling

A refusal SHALL carry `retry` for a misplaced field only when exactly one declared field of this tool is a close spelling of its name, the call does not already supply it, and the moved call validates. `retry.arguments` SHALL hold the value under the close field and set the unknown field to `null`, and SHALL wrap the single value in a one-item list when the close field is a list. Any other field, such as `dry_run`, `validate_only`, `page`, `offset`, `note` or `id`, SHALL get no `retry`.

#### Scenario: A single file passed where a list is taken
- **WHEN** a client calls save_evidence with `file` holding one file handle and every required field present
- **THEN** `retry.arguments` carries the handle as a one-item list under `files`, and sets `file` to `null`

#### Scenario: A misspelled limit
- **WHEN** a client calls query_records with `limt` holding a number
- **THEN** `retry.arguments` carries the number under `limit`, and sets `limt` to `null`

#### Scenario: A dry run flag gets no retry
- **WHEN** a client calls edit_record with `dry_run` set to true and every required field present
- **THEN** the refusal says `dry_run` is not a field of this tool
- **AND** the refusal carries no `retry`, so no agent commits an edit that it meant to preview

#### Scenario: A validate-only flag gets no retry
- **WHEN** a client calls add_record with `validate_only` set to true and every required field present
- **THEN** the refusal carries no `retry`, so no agent holds a record that it meant to validate

#### Scenario: A paging field gets no retry
- **WHEN** a client calls query_records with `page` or `offset` holding a number
- **THEN** the refusal carries no `retry`, so no value moves into `limit`

#### Scenario: A note under an unknown name
- **WHEN** a client calls edit_record without `why` and with a text `note`, or add_record without `why` and with a text `notes`
- **THEN** the refusal names `why` as missing
- **AND** the refusal carries no `retry`, so the note is not moved into `why`
