## ADDED Requirements

### Requirement: An Argument Refusal Names Every Problem At Once

A typed tool's argument refusal SHALL name every missing required field, every unknown field and the first other error of each remaining field in one reply, in the tool's own field names. The code SHALL be `MISSING_ARGUMENT` when fields are only missing, else `INVALID_ARGUMENT`. `retry` SHALL be absent unless the move of a misplaced field supplies every missing required value.

#### Scenario: A call missing every required field
- **WHEN** a client calls add_record with no arguments
- **THEN** one refusal names every required field of add_record
- **AND** the refusal carries no `retry`

#### Scenario: Missing and unknown fields in one call
- **WHEN** a client calls edit_record with one unknown field and two required fields absent
- **THEN** one refusal names the unknown field and both missing fields

### Requirement: A Misplaced Field Is Pointed To Where It Belongs

When a typed tool refuses an unknown field, the refusal SHALL name the other typed tools that take the value's type under that name. When none is named, it SHALL list as `candidates` every free field of this tool that takes the value's type, a required field that the call lacks first. When another typed tool is named, it SHALL list no candidate field of this tool. The pointer SHALL be decided from declared field names and value types only.

#### Scenario: A text query on query_records
- **WHEN** a client calls query_records with a text `query`
- **THEN** the refusal names search_memory
- **AND** the refusal does not list the other text fields of query_records

#### Scenario: A note that other typed tools take
- **WHEN** a client calls edit_record with an unknown `note` and without `why`
- **THEN** the refusal names add_observation, edit_note and supersede_note with a plural verb
- **AND** the refusal lists no candidate field of edit_record and carries no `candidates`

#### Scenario: An unknown text field that no typed tool takes
- **WHEN** a client calls edit_record with an unknown text field that no other typed tool declares, and without `why`
- **THEN** `candidates` lists `why` first, then up to four other free fields of edit_record that take text
- **AND** the refusal carries no `retry`, because more than one free field takes the value

#### Scenario: A reply field name passed where the call takes the row
- **WHEN** a client calls edit_record with `id` holding a row id and every other required field present
- **THEN** the refusal names `record` first

### Requirement: A Retry Moves A Value Only Where Its Type Alone Decides

The moved value SHALL ride in `retry`, whose `arguments` the agent reads, only where the value fits exactly one free field of the tool, counting every field the call has not supplied, required or not. A value that fits two or more free fields SHALL get no `retry`, because a type says nothing about meaning.

#### Scenario: A single file passed where a list is taken
- **WHEN** a client calls save_evidence with `file` holding one file handle and every required field present
- **THEN** `retry.arguments` carries the handle as a one-item list under `files`

#### Scenario: A row id where other text fields are free
- **WHEN** a client calls edit_record with `id` holding a row id and every other required field present
- **THEN** the refusal carries no `retry`, because `body` and `held` take text too

#### Scenario: A note under an unknown name
- **WHEN** a client calls edit_record without `why` and with a text `note`, or add_record without `why` and with a text `notes`
- **THEN** the refusal names `why` as missing
- **AND** the refusal carries no `retry`, so the note is not moved into `why`
