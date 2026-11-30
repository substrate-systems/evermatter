## ADDED Requirements

### Requirement: A Unit's Relation Edges Take The Unit's Dates
An edge that a rich unit's `relations:` row authors SHALL carry the unit's `as_of` and `until` dates. Recall SHALL treat an edge past its `until` date as history: a read of the page SHALL still show it, and it SHALL NOT count as a current relation.

#### Scenario: An ended relationship stays readable
- **WHEN** a unit with `until: 2021-03-31` carries `spouse_of` to another page and the date has passed
- **THEN** a read of the page shows the relation as history
- **AND** the relation is not reported as current
