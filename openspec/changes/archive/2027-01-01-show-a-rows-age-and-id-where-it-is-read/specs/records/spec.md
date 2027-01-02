## ADDED Requirements

### Requirement: Title matches and newest ledger rows state when they last changed

Each exact-title match of `query_records`, and each row under `newest` in a `subject_records` entry, SHALL carry `changed`, its basis and the date-passed note under the rules of a `query_records` row. Where those rules show the caller no age, the reply or the entry SHALL say so once. The times SHALL come from one statement per page or entry, over the primary key. The size limits of the page and the entry SHALL include them.

#### Scenario: An exact-title match shows its age

- **WHEN** `query_records` finds a row by its exact title, and a date that the match shows passed since the row last changed
- **THEN** the match carries `changed` and the date-passed note that a query of the row shows

#### Scenario: A newest ledger row shows its age

- **WHEN** a turn gets a `subject_records` entry with its newest rows
- **THEN** each of those rows carries `changed`, and the packet is charged for it

#### Scenario: Another audience reads a match whose link it may not see

- **WHEN** a collection declares a link field, and a caller from whom egress can hold back a link finds a row by its exact title
- **THEN** the match reads `changed: "withheld"` with no note, and the reply stays equal when only that link changes

### Requirement: Typed rows and latest rows carry the row id

For the owner on a connection that no connector limits, each row of the queried Records store collection in a version-1 reply SHALL carry the row id that `edit_record` takes. The row of a `latest` aggregate SHALL carry the id of a flat query row. The id SHALL take the name `id`, or `row_id` where the collection declares `id`. A typed row whose age the store cannot read, a related row, a grouped row and a Planning row SHALL carry none.

#### Scenario: An agent corrects the typed row it read

- **WHEN** the owner's agent passes the id of a typed row or of a `latest` row to `edit_record`
- **THEN** the edit changes that row, with no second query

#### Scenario: A connector may not see the row's link

- **WHEN** the owner reads a typed row through a connector that may not see the page the row links
- **THEN** the row reads `changed: "withheld"` and carries no row id

#### Scenario: A connector limits the owner

- **WHEN** the owner reads a typed row through a connector that limits the owner's scopes
- **THEN** the row carries no row id, and its age follows the link rule of the scenario above

### Requirement: Replies that promise no row age

Outside recall's `records` block, a `query_records` row, an exact-title match and a `subject_records` entry's newest rows, a reply that shows row values SHALL promise no row age and no date-passed note. Examples are a related row that a reference brings in, a Planning row, a SQL result and a timeline.

#### Scenario: A related row shows no age

- **WHEN** a version-1 query brings in a related row through a reference
- **THEN** the related row carries no `changed`, no date-passed note and no row id

## REMOVED Requirements

### Requirement: Other replies promise no row age

**Reason**: An exact-title match and the newest rows of `subject_records` now show an age, so the requirement and its scenario are false.

**Migration**: "Title matches and newest ledger rows state when they last changed" covers the two replies. "Replies that promise no row age" covers the rest.
