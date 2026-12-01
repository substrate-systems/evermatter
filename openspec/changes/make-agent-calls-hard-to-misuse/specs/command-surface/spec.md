## ADDED Requirements

### Requirement: An Argument Refusal Names Every Problem At Once

A typed tool's argument refusal SHALL name every missing required field, every unknown field and the first other error of each remaining field in one reply, in the tool's own field names. The code SHALL be `MISSING_ARGUMENT` when fields are only missing, else `INVALID_ARGUMENT`. The refusal SHALL carry no `retry`: the caller says what it meant, and this refusal offers no call to follow.

#### Scenario: A call missing every required field
- **WHEN** a client calls add_record with no arguments
- **THEN** one refusal names every required field of add_record
- **AND** the refusal carries no `retry`

#### Scenario: Missing and unknown fields in one call
- **WHEN** a client calls edit_record with one unknown field and two required fields absent
- **THEN** one refusal names the unknown field and both missing fields

### Requirement: A Typed Tool Refusal Is An Exception To One Minimal-Reply Rule

A typed tool's argument refusal SHALL name every missing required field, not "at most three, then N more" as the unarchived `return-minimal-agent-replies` delta requires: the agent needs each one to fix the call in one corrected call. It lists at most eight problems of each kind.

#### Scenario: A tool with four required fields
- **WHEN** a client calls supersede_note with no arguments
- **THEN** one refusal names all four required fields, the most that any typed tool declares
- **AND** the refusal does not end with "and N more"

### Requirement: A Misplaced Field Is Pointed To By Declared Names Only

For each unknown field the refusal SHALL point, from declared field names alone, first to this tool's close spellings (three at most, best first), then to the other typed tools that declare the exact name (three at most, then "and N more"). With neither, `candidates` SHALL list the call's missing required fields, then the tool's other fields in declared order. The value's type or meaning SHALL NOT pick a field or tool.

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

#### Scenario: A misspelled field gets its close match first
- **WHEN** a client calls add_record with `sensitvity` holding text and without `why`
- **THEN** the message names `sensitivity` first and `candidates` lists `sensitivity` first
- **AND** `candidates` lists no field of add_record only because it takes text

#### Scenario: A close spelling comes before the tools that declare the name
- **WHEN** a client calls edit_plan_item with `item` where `plan_item` belongs
- **THEN** the message names `plan_item` as the nearest field, then add_record and add_plan_item as the tools that take `item`
- **AND** `candidates` lists `plan_item` first

#### Scenario: A name with no spelling or tool to point to
- **WHEN** a client calls edit_record with an unknown `id`, with `record` absent
- **THEN** `candidates` lists `record` first, then the other fields of edit_record in declared order

### Requirement: An Unknown Field Gets No Retry

A refusal for an unknown field SHALL carry no `retry`. A close spelling can be the opposite of what the caller meant, and an agent follows `retry` as the call that can succeed. The refusal names the nearest fields and leaves the choice to the caller.

#### Scenario: A flag that a close spelling would flip
- **WHEN** a client calls edit_note with `no_overwrite`, `replace_first`, `replace_once` or `skip_missing` set to true
- **THEN** the refusal names `overwrite`, `replace_all` or `create_missing` as the nearest field, as the spelling is close
- **AND** the refusal carries no `retry`, so no agent turns the flag into its opposite
- **AND** the same holds for `ascending` on query_records and query_plan_items, whose nearest field is `descending`

#### Scenario: A single file passed where a list is taken
- **WHEN** a client calls save_evidence with `file` holding one file handle and every required field present
- **THEN** the refusal names `files` as the nearest field, and `candidates` lists `files` first
- **AND** the refusal carries no `retry` and does not echo the handle

#### Scenario: A misspelled limit
- **WHEN** a client calls query_records with `limt` holding a number
- **THEN** the refusal names `limit` as the nearest field, and `candidates` lists `limit` first
- **AND** the refusal carries no `retry`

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
