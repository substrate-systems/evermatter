## ADDED Requirements

### Requirement: A Unit Replacement Holds Only While Its Successor Holds

A unit with an `as_of` after the owner's day SHALL replace no unit that holds, and SHALL be served marked as not yet in force. A unit whose `until` has passed SHALL keep its target replaced only if another unit replaced it in turn; otherwise the target SHALL be served, marked with the change's days and not as confirmed in force. A target whose own `until` has passed SHALL stay ended. The day SHALL be the server's where no time zone is set.

#### Scenario: A change starts tomorrow

- **WHEN** a unit that starts tomorrow supersedes today's rule
- **THEN** today's rule is served in force
- **AND** the change is served marked with its start

#### Scenario: A temporary change has ended

- **WHEN** the successor's end date has passed and nothing replaced it
- **THEN** the earlier unit is served, marked with the days of the change and not as confirmed in force

#### Scenario: The earlier unit had ended itself

- **WHEN** a temporary successor's end date has passed and the earlier unit's own end date has passed too
- **THEN** the earlier unit is not served

#### Scenario: A planned change is changed before its day

- **WHEN** a unit that starts no later than a planned one supersedes it
- **THEN** the planned unit is not served
