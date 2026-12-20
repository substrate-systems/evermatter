## ADDED Requirements

### Requirement: The capture skill teaches how to record a change

The capture skill SHALL teach agents to add a changed fact and close its predecessor with `until` only when its last day is known. If a confirmed change has no known last day, the new unit SHALL supersede the predecessor without supplying an end date. A correction SHALL supersede the old unit and keep what was believed. A plan SHALL retire nothing. On a requested capture, uncertain reports SHALL stay open. The skill SHALL grant no authority to save and prescribe no fixed reply.

#### Scenario: A change in the world closes the old unit

- **WHEN** a person says that a supplier moved its workshop to a new town and gives the last day at the old site, and memory holds a unit that gives the old town
- **THEN** the agent closes the old unit with `until` and adds a new unit for the new town
- **AND** the old unit reads as history once its `until` has passed

#### Scenario: An unknown end date stays unknown

- **WHEN** a requested capture establishes that the old workshop closed but gives no date
- **THEN** the agent records the closure as a successor and leaves `until` unset
- **AND** the old unit becomes history and retains its original start

#### Scenario: A correction keeps what was believed

- **WHEN** a person says that the date recorded for a delivery was wrong
- **THEN** the agent supersedes the old unit with a new unit
- **AND** the old unit stays readable

#### Scenario: A plan retires nothing

- **WHEN** a person says that the workshop will move next spring
- **THEN** the agent records the move as planned
- **AND** the unit that gives the current town is not closed

#### Scenario: An uncertain case is saved as open

- **WHEN** a person says that a supplier may have moved, and the report is a rumour
- **THEN** the agent saves the report as open
- **AND** it closes and supersedes no unit
