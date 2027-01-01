## ADDED Requirements

### Requirement: A plan item keeps the last day of a thing that ends
A write that sets `last_day` on a plan that names no due field SHALL add `last_day` as a date field where the plan lacks it, and name it as `dated.due`. The reply SHALL say so. The shipped plan example SHALL declare it. Where the field is no date, the reply SHALL say that the day gives no warning.

#### Scenario: A plan from before
- **WHEN** an agent saves a voucher with `window_end` and `last_day` in a plan that has no due field
- **THEN** the item is saved, and the reply says that the plan has a field for the last day

#### Scenario: A last day that the plan keeps as text
- **GIVEN** a plan that declares `last_day` as a text field and names no due field
- **WHEN** an agent sets `last_day`
- **THEN** the value is saved as text, the plan's `dated` stays as it is, and the reply says that this day gives no warning

### Requirement: A last day goes into the due field that the plan names
On a plan that names another field as its due day and declares no `last_day`, a write with `last_day` SHALL put the day into that field and say so, when the item has or gets a `window_end`. Else it SHALL be refused, and the message SHALL say to send the day to act by as `window_end` and the last day in the plan's due field.

#### Scenario: A plan with its own due field
- **GIVEN** a plan whose `dated.due` names `deadline`
- **WHEN** an agent saves a voucher with `window_end` and `last_day`
- **THEN** `deadline` holds the last day, and the reply says so

#### Scenario: The only day stands in the due field
- **GIVEN** the same plan, and an item whose day to act by stands in `deadline` and that has no `window_end`
- **WHEN** an agent sets `last_day` on it
- **THEN** the write is refused, `deadline` keeps its day, and the message names where each of the two days goes

### Requirement: The day to act by is not after the last day
A write that sets the end or the due day of an item that holds both and no start SHALL be refused when the end would stand after the due day. The message SHALL name both days. Equal days SHALL be accepted. A write that sets neither day SHALL NOT be refused for their order, and reading a stored item SHALL NOT check it.

#### Scenario: Only the day to act by moves
- **GIVEN** an item with `window_end` 16 November and `last_day` 30 November
- **WHEN** a write sets `window_end` to 17 January alone
- **THEN** it is refused, and the message names 17 January and 30 November

#### Scenario: Used, though the days stand in the wrong order
- **GIVEN** an item that an earlier release left with an end after its due day
- **WHEN** the person says that they used it
- **THEN** the item is closed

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

### Requirement: A put-off past the last day says so
When a write puts an item off to a day after its end or its due day, the write SHALL be saved, and the reply SHALL name each of the two days that the put-off passes and say that nothing reminds the person before it.

#### Scenario: A voucher put off too far
- **GIVEN** an item that ends on the 11th
- **WHEN** an agent puts it off to the 18th
- **THEN** the item is put off, and the reply says that the 18th is after its last day, the 11th

#### Scenario: Put off past the day to book
- **GIVEN** a voucher to book by the 16th that ends on the 30th
- **WHEN** an agent puts it off to the 20th
- **THEN** the item is put off, and the reply says that the 20th is after the 16th, the day to act by, and that the voucher ends on the 30th
