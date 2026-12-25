## MODIFIED Requirements

### Requirement: A busy file-backed add or edit by row id of an undeclared field is refused before queueing

Where the snapshot checks run, the intake SHALL refuse at the call, with the direct call's code and message, an undeclared field in a file-backed Planning add that names no parent and no area, or in a file-backed Records edit by row id whose row the snapshot holds at the id's version. A Records refusal SHALL carry `retry_with` with `new_fields`. It SHALL queue the save while an open save may change a declaration. A refusal that reads the stored row SHALL stay with the replay.

#### Scenario: A busy file-backed Planning add with an undeclared field is refused at once

- **WHEN** an owner sends a `plan_memory` add to a file-backed collection with a field that the plan does not declare
- **AND** earlier saves are still queued and cannot change a declaration
- **THEN** the call returns `SCHEMA_UNKNOWN_FIELD` with the direct call's message
- **AND** the intake holds only the earlier saves

#### Scenario: A busy file-backed Records edit by row id with an undeclared field is refused at once

- **WHEN** an owner sends a `record_memory` update by `item_id` of a row of a file-backed collection with a field that the collection does not declare
- **AND** earlier saves are still queued and cannot change a declaration
- **THEN** the call returns `SCHEMA_UNKNOWN_FIELD` with the direct call's message
- **AND** the refusal carries `retry_with` naming the field under `new_fields`
- **AND** the intake holds only the earlier saves

#### Scenario: A queued revision that declares the field still queues the save

- **WHEN** a revision of the collection's manifest that declares the field is queued
- **AND** an owner sends the add or the edit by row id that sets that field
- **THEN** the save is queued behind the revision and applied

#### Scenario: A Cloud cell leaves the check to the writer

- **WHEN** a Cloud cell whose snapshot checks are off receives such a save while the store is busy
- **THEN** the save is queued and the replay gives the refusal

## ADDED Requirements

### Requirement: A busy edit by row id to a refused value is refused before queueing

Where the snapshot checks run, the intake SHALL refuse at the call an edit by row id whose supplied values the declaration alone refuses, in the store and in files, with the direct call's code and message, which name the allowed values of an enum. An open save SHALL queue the edit only when it may change a declaration. A refusal that reads the stored row SHALL stay with the replay.

#### Scenario: A value outside the list is refused at once

- **WHEN** an owner edits a row by its id to a value outside the field's enum while an unrelated save is queued
- **THEN** the call returns `SCHEMA_ENUM` with the direct call's message and the allowed values
- **AND** the row stays as it was, and the refused save keeps its input

### Requirement: A create at a path that can hold no files is refused before queueing

A Records or Planning create, and its validation, whose readable manifest gives a manifest path or a `storage.source` that can hold no files SHALL be refused for that path from its arguments alone, before any check that reads the vault. The intake SHALL give the same refusal at the call, whatever the store does and whatever other saves are open.

#### Scenario: The folder name holds a colon while a create is queued

- **WHEN** an owner creates a collection in a folder named `Repairs: garden` while another create is queued or applied
- **THEN** the call returns `INVALID_COLLECTION_PATH` and names the folder and the colon

### Requirement: A read by title says that a queued collection is being created

A Records or Planning read by the title of a collection whose create the same login has queued SHALL say, as retryable, that the collection is still being created and to read again shortly. Another login, and a read that cannot confirm its login or read the queue in time, SHALL get the answer for an unknown title. A queued revision to that title SHALL NOT count as a create.

#### Scenario: The login that sent the create reads by title

- **WHEN** a login's create of `Repairs` is queued and the login queries `Repairs`
- **THEN** the reply says that the collection is still being created and to read it again shortly

#### Scenario: Another login reads by the same title

- **WHEN** another login queries `Repairs` before that create ends
- **THEN** the reply is the one for a title that no collection has
