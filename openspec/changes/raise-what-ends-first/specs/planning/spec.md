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

### Requirement: A reply names both days when an item first gets the second
When a write gives an item its second day, or changes one of two, the reply SHALL name both: the day to act by and the last day.

#### Scenario: An older item gets a day to act by
- **GIVEN** an item that an earlier release saved with 16 November alone in the due field
- **WHEN** an agent sets `window_end` to 16 November
- **THEN** the reply says that 16 November is now the day to act by and the last day

### Requirement: The day to act by goes where the plan reads it
On a plan whose `dated` names its own end, a write that sets `window_end` and not that end SHALL put the day into that end and say so. Where `dated` names a start and no end, or names one field for both days, a write that sends `window_end` and the last day, under either name, SHALL be refused, and the message SHALL name what to add to the plan. There, a write of `window_end` alone SHALL be saved, and where the plan does not read that day, the reply SHALL say that it gives no warning.

#### Scenario: A plan with a start, an end and a due day of its own
- **GIVEN** a plan whose `dated` names `begins`, `finishes` and `deadline`
- **WHEN** an agent saves a voucher with `window_end` 16 November and `deadline` 30 November
- **THEN** `finishes` holds the 16th and `deadline` the 30th, the reply says so, and the agenda warns before the 16th

#### Scenario: A plan that names a start and no end
- **WHEN** an agent sends both days to a plan whose `dated` names `begins` and `deadline`
- **THEN** the write is refused, and the message says to name an end in the plan

#### Scenario: One field for both days
- **WHEN** an agent sends both days to a plan whose `dated.due` is `window_end`
- **THEN** the write is refused, neither day is lost from the message, and it says to name another due field

### Requirement: The order of the two days refuses no save
A write that leaves an item with its end after its due day SHALL be saved, and when it sets one of the two days the reply SHALL name both. Equal days need no remark of their own.

#### Scenario: Only the day to act by moves
- **GIVEN** an item with `window_end` 16 November and `last_day` 30 November
- **WHEN** a write sets `window_end` to 17 January alone
- **THEN** the item is saved, and the reply says that the day to act by, 17 January, is after the last day, 30 November

#### Scenario: The work ends after its deadline
- **GIVEN** a task due on 30 November
- **WHEN** the person says that they will finish on 5 December
- **THEN** the item is saved with both days, and the reply names them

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
When a write puts an item off to a day after its end or its due day, and that day is still ahead, the write SHALL be saved, and the reply SHALL say that nothing reminds the person before it. For an item that ends, the reply SHALL name the day to act by and the last day.

#### Scenario: A voucher put off too far
- **GIVEN** an item that ends on the 11th
- **WHEN** an agent puts it off to the 18th
- **THEN** the item is put off, and the reply says that the 18th is after its last day, the 11th

#### Scenario: Put off past the day to book
- **GIVEN** a voucher to book by the 16th that ends on the 30th
- **WHEN** an agent puts it off to the 20th
- **THEN** the item is put off, and the reply says that the 20th is after the 16th, the day to act by, and that the voucher ends on the 30th

### Requirement: Planning manifests support guarded validation, revision, and rebaseline
Planning SHALL expose read-only create-mode and revision-mode manifest validation and guarded mutating revision and rebaseline. Both mutations SHALL preserve collection and Planning identity, append the profile-appropriate audit event, establish the required reader floor, and publish all affected canonical files atomically. Under its own authority, a write that sets a window or `last_day`, or puts an item off, adds the fields that the plan lacks and appends `plan_revise`.

#### Scenario: Revision preflight returns exact guards

- **WHEN** revision-mode validation accepts a complete replacement Planning manifest
- **THEN** it returns exactly the current expected manifest and container hashes needed by guarded revision and performs no write

#### Scenario: Stale Planning revision refuses

- **WHEN** the manifest or collection container changes after validation
- **THEN** revision refuses with the stable stale lifecycle error and changes no canonical or audit file

#### Scenario: Rebaseline acknowledges only measured gaps

- **WHEN** a caller supplies missing, extra, or stale audit gap codes to Planning rebaseline
- **THEN** it refuses rather than blessing unmeasured history or silently discarding a gap

#### Scenario: A windowed write revises the plan's schema
- **WHEN** a permitted write sets `window_start` on a plan whose schema lacks the window fields
- **THEN** the schema gains `window_start` and `window_end`, one `plan_revise` audit event records it, and the reply names the added fields
