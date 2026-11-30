## ADDED Requirements

### Requirement: A Unit's Relation Edges Take The Unit's Dates
An edge that a rich unit's `relations:` row authors SHALL carry the unit's `as_of` and `until` dates and their precision. Recall SHALL treat an edge past its `until` date as history: a read of the page SHALL still show it, and it SHALL NOT count as a current relation. The `find` relation filter SHALL return such an edge marked as history.

#### Scenario: An ended relationship stays readable
- **WHEN** a unit with `until: 2021-03-31` carries `spouse_of` to another page and the date has passed
- **THEN** a read of the page shows the relation as history
- **AND** the relation is not reported as current

### Requirement: Unit Dates State Their Precision
`as_of` and `until` SHALL stay ISO calendar dates. A unit MAY add `as_of_precision` and `until_precision` with a value from the core date-precision pack: `day` (the default), `month`, `year`, or, for `until` only, `on_or_before`. A read SHALL show each date at its stated precision.

#### Scenario: A year-precision start
- **WHEN** a unit records `as_of: 2019-01-01` and `as_of_precision: year`
- **THEN** a read shows the start as 2019

#### Scenario: An end known only by an upper bound
- **WHEN** a unit records `until: 2026-11-27` and `until_precision: on_or_before`
- **THEN** a read shows the relation as ended by 27 November 2026 and treats it as history
