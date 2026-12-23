## MODIFIED Requirements

### Requirement: A failed queued save stays visible

A queued save whose application ends in a refusal other than contention SHALL be recorded as `failed` with the public refusal and SHALL keep its arguments. The service SHALL NOT change a queued save to make it apply, and SHALL NOT delete a failed save by itself. The owner SHALL be able to list queued and failed saves and dismiss a failed one with `exomem intake list` and `exomem intake dismiss <id>`. An applied save SHALL keep its compact outcome and drop its arguments. Statement removal, as the `statement-removal` capability defines it, MAY replace words inside that outcome.

#### Scenario: A stale edit fails visibly

- **WHEN** a queued `edit_memory` carries a hash guard
- **AND** the page changes before the edit is applied
- **THEN** the save is recorded `failed` with the guard's refusal
- **AND** reading it returns the refusal and the original arguments
