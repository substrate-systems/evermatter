## RENAMED Requirements

- FROM: `### Requirement: The declared value refusal holds nothing and names the resend`
- TO: `### Requirement: The declared value refusal holds nothing and equals the direct refusal`

## MODIFIED Requirements

### Requirement: The declared value refusal holds nothing and equals the direct refusal

A declared Records refusal SHALL carry the refusal code, the field, the allowed values in its message and the per-field issues. A declared Planning refusal SHALL carry the code and message that the commit's rule gives for that value. Each SHALL carry the remediation that the direct call gives for the same input, and SHALL hold nothing: no candidate is held and the intake keeps no copy of the save. It SHALL leave through the same terminal egress filter as a direct refusal.

#### Scenario: A busy refusal leaves through the egress filter as a direct one does

- **WHEN** a collection's declared values include a credential
- **AND** an owner sends an `add_record` with an undeclared value, once directly and once behind the queue
- **THEN** both calls return `SCHEMA_ENUM` with the credential blocked
- **AND** the busy refusal says that nothing is held

#### Scenario: A busy file-backed Planning update gets the direct remediation

- **WHEN** an owner sends a `plan_memory` update of a file-backed item that names an undeclared field, once directly and once behind the queue
- **THEN** both calls return `INVALID_PLAN` with the same message and the same remediation

## ADDED Requirements

### Requirement: A busy save to a folder path is refused before queueing

The intake SHALL refuse at the call a Records or Planning save whose `collection` is a path with no manifest name, with the code, message and remediation that the direct call gives, unless an open save may change a declaration. It SHALL queue the save while such a save is open, in flight or accepted since the check began.

#### Scenario: A folder path is refused at once

- **WHEN** an owner sends a `record_memory` append or a `plan_memory` add to the path of a folder, whether the folder holds a collection or not, while an earlier save is queued
- **THEN** the call returns `INVALID_COLLECTION_PATH` with the direct call's message and remediation
- **AND** the intake holds only the earlier save

#### Scenario: A queued creation keeps the save queued

- **WHEN** a `plan_memory` creation of a collection is queued
- **AND** an owner sends an add to the folder path of that collection
- **THEN** the add is queued behind the creation

### Requirement: The queue listing says when the service is starting

`evermatter intake` SHALL answer `SERVICE_STARTING`, with the instruction to run the command again, when the service holds the store's initialization lock past its wait, and SHALL never end in a traceback.

#### Scenario: The listing during a restart

- **WHEN** the service holds the idempotency store's initialization lock
- **AND** an owner runs `evermatter intake list`
- **THEN** the command exits with status 1 within the lock's wait and prints `SERVICE_STARTING` with a remediation
