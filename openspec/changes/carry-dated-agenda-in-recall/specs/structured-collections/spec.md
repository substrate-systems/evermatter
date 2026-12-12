## ADDED Requirements

### Requirement: A collection declares which dates bind the person
A collection manifest MAY declare `dated`. It SHALL name at least one of `starts` and `due`. Each of `starts`,
`ends` and `due` SHALL name a field of type `date` or `datetime`. A derived collection SHALL NOT declare it. A
manifest that breaks this SHALL be refused, and nothing SHALL be saved.

#### Scenario: A declaration names a text field
- **WHEN** a manifest declares `dated: {starts: notes}` and `notes` is a string field
- **THEN** the manifest is refused with a message that names `notes` and the allowed types

#### Scenario: A deadline-only collection
- **WHEN** a manifest declares `dated: {due: pay_by}` and `pay_by` is a date field
- **THEN** the manifest is accepted

#### Scenario: A declaration with no date role
- **WHEN** a manifest declares `dated: {ends: finish}` and no `starts` or `due`
- **THEN** the manifest is refused with a message that asks for `starts` or `due`

#### Scenario: A derived collection
- **WHEN** a derived collection declares `dated`
- **THEN** the manifest is refused, as a derived collection's `subject` is

### Requirement: A dated declaration names states as data
A `dated` declaration MAY name a `state` field and a `label` field. Its `closed_states` SHALL list values of the
`state` field and SHALL require `state`. When the `state` field declares its choices, each listed value SHALL be
one of them.

#### Scenario: A closed state that is not a choice
- **WHEN** the `state` field declares the choices `booked` and `cancelled` and `closed_states` lists `called-off`
- **THEN** the manifest is refused with a message that names `called-off` and the choices

### Requirement: Plans have a date default and Records opt in
A Planning collection with `window_start` and no declared `starts` or `ends` SHALL use `window_start` for its start.
It SHALL use `window_end` for its end when present and retain any declared `due`. A Records collection without
`dated` SHALL contribute no dated rows.

#### Scenario: A plan gets the window default
- **WHEN** a Planning collection's schema has `window_start` and `window_end` and its manifest declares no `dated`
- **THEN** its items are indexed with those fields as start and end

#### Scenario: A due declaration leaves the default window intact
- **WHEN** a Planning manifest declares only `due` and the schema has window fields
- **THEN** the agenda reads the default window and the declared deadline

#### Scenario: A plan with a start only
- **WHEN** a Planning collection's schema has `window_start` and no `window_end`
- **THEN** the default window indexes the start without an end, and an explicitly declared deadline still applies

#### Scenario: A reading date does not join
- **WHEN** a Records collection has a `measured_on` date field and declares no `dated`
- **THEN** none of its rows reaches the agenda

### Requirement: The store keeps a date index in the write transaction
The collection store SHALL keep `item_dates`. Each entry SHALL hold the collection, the row, its family (Planning
or Records), the declared start, end and due values each with its kind (`date` or `datetime`), and the raw status
(Planning) or `state` (Records) value. It SHALL hold no titles. The write that saves, changes or retracts a row
SHALL update it in the same transaction.

#### Scenario: A retracted appointment leaves the index
- **WHEN** a dated appointment row is retracted
- **THEN** no agenda list shows it, and no rebuild is needed

### Requirement: The date index covers every plan and reports warming
Every Planning row SHALL be indexed, dated or not. Records rows SHALL be indexed only from collections that
declare `dated`. A changed `dated` declaration SHALL reset that collection's index to warming and rebuild it in
bounded batches. A reader SHALL report a warming collection as warming, with its cause, never as having no dates.

#### Scenario: A declaration added later
- **WHEN** an owner adds `dated` to a collection that already holds rows
- **THEN** that collection reads as warming until its backfill completes, and then its rows are listed

#### Scenario: The backfill does not wait on another capability
- **WHEN** the records-summary capability is off
- **THEN** the date index still builds and warms
