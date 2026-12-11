## ADDED Requirements

### Requirement: A collection declares which dates bind the person
A collection manifest MAY declare `dated`. Its `starts` role SHALL be present, and its `starts`, `ends` and `due`
roles SHALL each name a field of type `date` or `datetime`. A manifest that breaks this SHALL be refused, and
nothing SHALL be saved.

#### Scenario: A declaration names a text field
- **WHEN** a manifest declares `dated: {starts: notes}` and `notes` is a string field
- **THEN** the manifest is refused with a message that names `notes` and the allowed types

### Requirement: A dated declaration names states as data
A `dated` declaration MAY name a `state` field and a `label` field. Its `closed_states` and `awaiting_states` SHALL
list values of the `state` field. No value SHALL be in both lists.

#### Scenario: A state value both closes and awaits
- **WHEN** a manifest lists `pending` in both `closed_states` and `awaiting_states`
- **THEN** the manifest is refused with a message that names `pending`


### Requirement: Plans have a date default and Records opt in
A Planning collection whose schema has `window_start` and `window_end`, and whose manifest declares no `dated`,
SHALL be read as declaring `{starts: window_start, ends: window_end}`. A Records collection without `dated` SHALL
contribute no dated rows.

#### Scenario: A plan gets the window default
- **WHEN** a Planning collection's schema has `window_start` and `window_end` and its manifest declares no `dated`
- **THEN** its items are indexed with those fields as start and end

#### Scenario: A reading date does not join
- **WHEN** a Records collection has a `measured_on` date field and declares no `dated`
- **THEN** none of its rows reaches the agenda

### Requirement: The store keeps a date index in the write transaction
The collection store SHALL keep `item_dates`. Each entry SHALL hold the collection, the row, the declared start,
end and due values, and the raw status value (Planning) or `state` value (Records). The index SHALL hold no
titles. The write that saves, changes or retracts a row SHALL update the index in the same transaction.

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
