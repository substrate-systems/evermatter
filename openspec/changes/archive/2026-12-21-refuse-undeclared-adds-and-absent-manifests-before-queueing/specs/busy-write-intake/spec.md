## ADDED Requirements

### Requirement: A busy file-backed add or edit by row id of an undeclared field is refused before queueing

Where the snapshot checks run, the intake SHALL refuse at the call two file-backed saves of an undeclared field, with the direct call's code and message: a Planning add that names no parent and no area, and a Records edit by row id whose row the snapshot holds at the version that the id names. A Records refusal SHALL carry `retry_with` with `new_fields`. It SHALL queue the save while an open save may change a declaration, and SHALL leave every other refusal of an edit by row id to the replay.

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

### Requirement: A busy save to a manifest path that no file holds is refused before queueing

The intake SHALL refuse at the call a Records or Planning save whose `collection` is a manifest path that names no file, with the code and message that the direct call gives, `COLLECTION_NOT_FOUND`, unless an open save may change a declaration. It SHALL queue the save while such a save is open, in flight or accepted since the check began.

#### Scenario: A manifest path that no file holds is refused at once

- **WHEN** an owner sends a `record_memory` append or a `plan_memory` add to a manifest path that no file holds, while an earlier save is queued
- **THEN** the call returns `COLLECTION_NOT_FOUND` with the direct call's message
- **AND** the intake holds only the earlier save

#### Scenario: A queued creation keeps the save queued

- **WHEN** a `record_memory` creation of a collection at that manifest path is queued
- **AND** an owner sends an append to the path
- **THEN** the append is queued behind the creation and applied
