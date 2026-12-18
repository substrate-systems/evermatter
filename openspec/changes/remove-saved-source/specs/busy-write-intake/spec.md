## MODIFIED Requirements

### Requirement: A failed queued save stays visible

A queued save whose application ends in a refusal other than contention SHALL be recorded as `failed` with the public refusal and SHALL keep its arguments unless their Source is removed. The service SHALL NOT change a queued save to make it apply, and SHALL NOT delete a failed save by itself. The owner SHALL be able to list queued and failed saves and dismiss a failed one with `exomem intake list` and `exomem intake dismiss <id>`.

#### Scenario: A stale edit fails visibly

- **WHEN** a queued `edit_memory` carries a hash guard
- **AND** the page changes before the edit is applied
- **THEN** the save is recorded `failed` with the guard's refusal
- **AND** reading it returns the refusal and the original arguments

#### Scenario: A failed save of a removed Source

- **WHEN** the owner removes a Source and a failed save still carries its text
- **THEN** the save stays listed as failed, without its arguments, and names the removal

## ADDED Requirements

### Requirement: An applied queued save drops its arguments

An applied save SHALL keep its compact outcome and drop its arguments.

#### Scenario: Reading an applied save

- **WHEN** a queued save has been applied and the owner reads it
- **THEN** the reply holds its outcome and not its arguments
