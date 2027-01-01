## ADDED Requirements

### Requirement: A plan item keeps the last day of a thing that ends
A write that sets `last_day` on a plan that names no due field SHALL add `last_day` as a date field where the plan lacks it, and name it as `dated.due`. The reply SHALL say so. The shipped plan example SHALL declare it. On a plan that names another field as its due day, the write SHALL be refused, and the message SHALL say to leave `last_day` out and to keep the day in the title. It SHALL NOT name the plan's own field as the place for it.
#### Scenario: A plan from before
- **WHEN** an agent saves a voucher with `window_end` and `last_day` in a plan that has no due field
- **THEN** the item is saved, and the reply says that the plan has a field for the last day

#### Scenario: A plan with its own due field
- **GIVEN** a plan whose `dated.due` names `deadline`, and an item whose day to act by stands there
- **WHEN** an agent sets `last_day` on that item
- **THEN** the write is refused, `deadline` keeps its day, and the message says to keep the last day in the title

#### Scenario: A last day that the plan keeps as text
- **GIVEN** a plan that declares `last_day` as a text field and names no due field
- **WHEN** an agent sets `last_day`
- **THEN** the value is saved as text, and the plan's `dated` stays as it is

### Requirement: The day to act by is not after the last day
Where `last_day` is the plan's due field, a write SHALL be refused when the item, as it would stand, has a `window_end` after its `last_day`. The message SHALL name both days. Equal days SHALL be accepted.

#### Scenario: Only the day to act by moves
- **GIVEN** an item with `window_end` 16 November and `last_day` 30 November
- **WHEN** a write sets `window_end` to 17 January alone
- **THEN** it is refused, and the message names 17 January and 30 November

## MODIFIED Requirements

### Requirement: A Planning write adds Planning's window fields
A Planning write that sets `window_start` or `window_end` on a plan whose schema lacks either SHALL add both
fields, with their fixed Planning definitions, and the reply SHALL say so. Any other undeclared field SHALL still
be refused, except the fields that a put-off adds and the last day of a thing that ends.

#### Scenario: A windowed item in a plan without windows
- **WHEN** an agent adds an item with `window_start` and `window_end` to a plan whose schema lacks them
- **THEN** the item is saved, the plan's schema gains both fields, and the reply names the added fields

#### Scenario: A field Planning does not define
- **WHEN** an item carries an undeclared field `colour`
- **THEN** the write is refused as before
