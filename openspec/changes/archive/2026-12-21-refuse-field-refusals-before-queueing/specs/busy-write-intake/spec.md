## ADDED Requirements

### Requirement: A busy save's undeclared or missing required field is refused before queueing

Where the snapshot checks run, the intake SHALL refuse at the call a Records append or update, and a file-backed Planning update, whose own values name an undeclared field or leave out a required one, with the direct call's code and message. It SHALL queue the save while an open save may change the declaration. A Records refusal of an undeclared field SHALL carry `retry_with` with `new_fields` and no held candidate, and SHALL stand without it when reading that step runs out of its allowance.

#### Scenario: A busy file-backed Records append with an undeclared field is refused at once

- **WHEN** an owner sends a `record_memory` append to a file-backed collection with a field that the collection does not declare
- **AND** earlier saves are still queued and cannot change the declaration
- **THEN** the call returns `SCHEMA_UNKNOWN_FIELD` with the direct call's message
- **AND** the refusal carries `retry_with` naming the field under `new_fields`
- **AND** the intake holds only the earlier saves

#### Scenario: The next step runs out of its allowance

- **WHEN** the same append is sent and reading the next step exhausts its own allowance
- **THEN** the call still returns `SCHEMA_UNKNOWN_FIELD`
- **AND** the refusal carries no `retry_with`

#### Scenario: A busy file-backed Planning update with an undeclared field is refused at once

- **WHEN** an owner sends a `plan_memory` update of an existing item of a file-backed collection by its `plan_id`
- **AND** the changes name a field that the plan does not declare, or delete a required field
- **AND** earlier saves are still queued and cannot change the declaration
- **THEN** the call returns `INVALID_PLAN` with the direct update's message
- **AND** the intake holds only the earlier saves

#### Scenario: A queued revision that declares the field still queues the update

- **WHEN** a `plan_memory` revision that declares the field is queued
- **AND** an owner sends an update of a file-backed Planning item that sets that field
- **THEN** the update is queued behind the revision

#### Scenario: A Cloud cell leaves the check to the writer

- **WHEN** a Cloud cell whose snapshot checks are off receives such an update while the store is busy
- **THEN** the update is queued and the replay gives the refusal
