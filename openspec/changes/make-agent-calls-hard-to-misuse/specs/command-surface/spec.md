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

When a typed tool refuses an unknown field, the refusal SHALL name the field of this tool, or the other typed tools, that take a value of that type under that name or under another declared name. A required field that the call lacks and that takes the value's type SHALL be named first. A field that this tool takes under another name SHALL ride in `retry_with` with the caller's own value. The pointer SHALL be decided from declared field names and value types only.

#### Scenario: A single file passed where a list is taken
- **WHEN** a client calls save_evidence with `file` holding one file handle
- **THEN** the refusal names `files` and carries the handle as a one-item list in `retry_with`

#### Scenario: A text query on query_records
- **WHEN** a client calls query_records with a text `query`
- **THEN** the refusal names search_memory
- **AND** the refusal does not list the other text fields of query_records

#### Scenario: A reply field name passed where the call takes the row
- **WHEN** a client calls edit_record with `id` holding a row id and every other required field present
- **THEN** the refusal names `record` first and carries the value under `record` in `retry_with`
