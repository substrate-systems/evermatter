## MODIFIED Requirements

### Requirement: A busy save to a manifest path that no file holds is refused before queueing

The intake SHALL refuse at the call a Records or Planning save whose `collection` is a manifest path that names no file, with the code and message that the direct call gives, `COLLECTION_NOT_FOUND`, unless an open save may change a declaration. It SHALL queue the save while such a save is open, in flight or accepted since the check began, but SHALL answer busy while a create of this path that lists the files before its turn, and that the queue does not apply, is in flight.

#### Scenario: A manifest path that no file holds is refused at once

- **WHEN** an owner sends a `record_memory` append or a `plan_memory` add to a manifest path that no file holds, while an earlier save is queued
- **THEN** the call returns `COLLECTION_NOT_FOUND` with the direct call's message
- **AND** the intake holds only the earlier save

#### Scenario: A queued creation keeps the save queued

- **WHEN** a `record_memory` creation of a collection at that manifest path is queued
- **AND** an owner sends an append to the path
- **THEN** the append is queued behind the creation and applied

#### Scenario: A creation that is not queued makes the save busy

- **WHEN** a creation at that manifest path that lists the vault's files before its turn runs without having been queued
- **AND** an owner sends an append to the path
- **THEN** the append answers busy and does not queue
