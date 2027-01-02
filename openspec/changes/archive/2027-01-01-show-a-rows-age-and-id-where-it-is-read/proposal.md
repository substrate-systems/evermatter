## Why

A Records row that `query_records` returns says when it last changed and carries an id, so an agent can see that the row is old and correct it. Some replies show the same rows without one of the two. An exact-title match and the newest rows of `subject_records` carry no age. A typed row and the row of a `latest` aggregate carry no id. The agent then takes an old row as current, or needs a second query to edit a typed or `latest` row. A title match and a newest row gain an age here but no id: an edit of one still takes its id from a query.

This change follows `serve-current-records-at-decision-time`, which archives first.

## What Changes

- An exact-title match and each newest row of a `subject_records` entry carry `changed`, its basis and the date-passed note, under the rules of a query row.
- A typed (version 1) row of the queried Records collection carries the id that `edit_record` takes, for the owner on a connection that no connector limits.
- The row of a `latest` aggregate carries the same id as a flat query row.
- The guidance says which replies show an age and an id.
- Planning rows, related rows, grouped rows, SQL results, timelines and file collections do not change.

## Capabilities

### Modified Capabilities

- `records`: which replies show a row's age and id.

## Impact

- Code: `row_ages.py`, `record_currency.py`, `collection_refs.py`, `title_lookup.py` and `subject_records.py`.
- Cost: one primary-key statement per page or entry. A reply that shows no row reads nothing more.
- Undo: revert the change. It stores nothing.
