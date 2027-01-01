## ADDED Requirements

### Requirement: A Unit Replacement Holds Only While Its Successor Holds

A unit with an `as_of` after the owner's day SHALL replace no unit that holds, and SHALL be served marked as not yet in force. A unit whose `until` has passed SHALL keep its target replaced only if another unit replaced it in turn; otherwise the target SHALL be served, marked with the change's days and not as confirmed in force. A target whose own `until` has passed SHALL stay ended.

#### Scenario: A change starts tomorrow

- **WHEN** a unit that starts tomorrow supersedes today's rule
- **THEN** today's rule is served in force
- **AND** the change is served marked with its start

#### Scenario: A temporary change has ended

- **WHEN** the successor's end date has passed and nothing replaced it
- **THEN** the earlier unit is served, marked with the days of the change and not as confirmed in force

#### Scenario: A temporary change was replaced in turn

- **WHEN** a successor's end date has passed and a third unit that holds supersedes that successor
- **THEN** only the third unit is served

#### Scenario: The earlier unit had ended itself

- **WHEN** a temporary successor's end date has passed and the earlier unit's own end date has passed too
- **THEN** the earlier unit is not served

#### Scenario: A planned change is changed before its day

- **WHEN** a unit that starts no later than a planned one supersedes it
- **THEN** the planned unit is not served

### Requirement: A Planned Unit That Was Replaced Early Never Holds

When a unit that holds replaces a planned unit from a day before its `as_of`, the planned unit SHALL never hold, also after that day. What it was to replace SHALL then be served marked as not confirmed in force, unless another unit replaced it. A replacement with the same `as_of` SHALL take the planned unit's place. One without an `as_of` SHALL count as earlier while the planned day is still to come.

#### Scenario: A planned change is called off

- **WHEN** a planned unit was to replace a rule, and a unit that holds since an earlier day supersedes the planned one
- **THEN** the rule is served marked as not confirmed in force, and the unit that holds is served without a mark
- **AND** both are served the same after the planned day

### Requirement: One Request Reads Its Units On One Day

A request SHALL read the start, the end and the review date of each unit on the same day: the owner's, or the server's where no time zone is set. A value that is kept between requests SHALL NOT hold the day.

#### Scenario: The day changes between two recalls

- **WHEN** a recall is served on the day before a unit's `as_of`, and another one on that day, with no write between them
- **THEN** the second recall serves the unit as in force
