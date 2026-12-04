## ADDED Requirements

### Requirement: A bulk upsert reply names the rows it did not apply

A `bulk_upsert` reply SHALL carry `unapplied` with the count and request positions of each row that it did not apply: each rejected row, and, when the batch did not commit, every row that was not unchanged. It SHALL name only rows known not to be applied, and never an unchanged row. A reply that applied every row SHALL omit the key. The compact reply SHALL carry `unapplied`, `committed` and each row's outcome.

#### Scenario: Skip mode names the rejected row

- **WHEN** a `bulk_upsert` with `on_reject: "skip"` rejects one of 24 rows
- **THEN** the reply reports `committed: true` and carries `unapplied` with a count of 1 and that row's request position
- **AND** the compact reply's summary says that it applied 23 of the 24 rows

#### Scenario: Abort mode names every row it did not write

- **WHEN** a `bulk_upsert` under the default `abort` rejects one row
- **THEN** the reply reports `committed: false` and `unapplied` names every row that was not unchanged

#### Scenario: A whole batch carries no unapplied key

- **WHEN** a `bulk_upsert` applies every row
- **THEN** the reply carries no `unapplied` key
