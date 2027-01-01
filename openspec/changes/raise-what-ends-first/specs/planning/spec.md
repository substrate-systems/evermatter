## ADDED Requirements

### Requirement: A Planning write keeps the last day of a thing that ends
A write that sets `last_day` on a plan that declares no due day SHALL add `last_day` as a date field and name it as `dated.due`, and the reply SHALL say so. When the plan names another field as its due day, the write SHALL be refused, and the message SHALL name that field. The shipped plan example SHALL declare `last_day`.

#### Scenario: A plan from before
- **WHEN** an agent saves a voucher with `window_end` and `last_day` in a plan without the field
- **THEN** the item is saved, and the reply says that the plan has a field for the last day

#### Scenario: A plan with its own field
- **GIVEN** a plan whose `dated.due` names `expires`
- **WHEN** an agent sets `last_day`
- **THEN** the write is refused, nothing changes, and the message names `expires`

#### Scenario: The last day is before the day to act by
- **WHEN** a write sets a `last_day` that is earlier than the item's `window_end`
- **THEN** the write is refused, and the message names both days
