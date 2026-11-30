## ADDED Requirements

### Requirement: A Unit's Relation Edges Take The Unit's Dates
An edge that a rich unit's `relations:` row authors SHALL carry the unit's `as_of` and `until` dates and their precision. Recall SHALL treat an edge past its `until` date as history: a read of the page SHALL still show it, and it SHALL NOT count as a current relation. The `find` relation filter SHALL return such an edge marked as history.

#### Scenario: An ended relationship stays readable
- **WHEN** a unit with `until: 2021-03-31` carries `spouse_of` to another page and the date has passed
- **THEN** a read of the page shows the relation as history
- **AND** the relation is not reported as current

### Requirement: History Follows The End's Precision
Every reader that decides whether a unit or edge has ended SHALL apply one rule: with `day` precision it is history from the day after `until`; with `month` or `year` from the first day of that month or year; with `on_or_before` from `until` itself.

#### Scenario: Ended this year
- **WHEN** a unit recorded today has `until` on the last day of this year and `until_precision: year`
- **THEN** it is history today

#### Scenario: Former, recorded today
- **WHEN** a unit has `until` equal to today and `until_precision: on_or_before`
- **THEN** it is history today

### Requirement: Unit Dates State Their Precision
`as_of` and `until` SHALL stay ISO calendar dates. A unit MAY add `as_of_precision` and `until_precision` with a value from the core date-precision pack: `day` (the default), `month`, `year`, or, for `until` only, `on_or_before`; a vault overlay SHALL NOT add values. Every result that shows a unit's dates SHALL carry each date's precision.

#### Scenario: A find result carries the precision
- **WHEN** `find` returns a unit with `as_of: 2019-01-01` and `as_of_precision: year`
- **THEN** the result carries the precision `year` beside the date

#### Scenario: A year-precision start
- **WHEN** a unit records `as_of: 2019-01-01` and `as_of_precision: year`
- **THEN** a read shows the start as 2019

#### Scenario: An end known only by an upper bound
- **WHEN** a unit records `until: 2026-11-27` and `until_precision: on_or_before`
- **THEN** a read shows the relation as ended by 27 November 2026 and treats it as history
