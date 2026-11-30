## ADDED Requirements

### Requirement: A Unit's Relation Edges Take The Unit's Dates
An edge that a rich unit's `relations:` row authors SHALL carry the unit's `as_of` and `until` dates and a pointer to the unit. Recall SHALL treat an edge past its `until` date, or with `until: unknown`, as history: a read of the page SHALL still show it, and it SHALL NOT count as a current relation. The `find` relation filter SHALL return such an edge marked as history.

#### Scenario: An ended relationship stays readable
- **WHEN** a unit with `until: 2021-03-31` carries `spouse_of` to another page and the date has passed
- **THEN** a read of the page shows the relation as history
- **AND** the relation is not reported as current

#### Scenario: Ended at an unknown time
- **WHEN** a unit with `until: unknown` carries `colleague_of` to another page
- **THEN** a read shows the relation as ended, date unknown, and not as current

### Requirement: Unit Dates Keep Their Precision
The `as_of` and `until` rows SHALL accept a year, a year and month, or a full date, and a read SHALL report each date at the precision it was written. `until` SHALL also accept `unknown`.

#### Scenario: A year-only start
- **WHEN** a unit records `as_of: 2019`
- **THEN** a read reports the start as 2019 and not as a day in 2019
