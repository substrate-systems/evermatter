# Proposal

## Why

SQLite reads a text in `sum`, `avg` or `total` as the number that it starts with, or as 0, and says nothing.
A column that holds `1:30:00`, `45 min` or `unknown` then gives a total that looks right and is wrong.
The structured query already refuses such a total, and the SQL mode did not.
The older dataset aggregate also counted a time as its first digits, and never said that it had left a value out or read only a part of it.

## What Changes

- The SQL mode refuses `sum`, `avg` and `total` over a text that is not a number, and names the repair.
- `sum` and `total` skip a blank text, as the older aggregate does. `avg` refuses it, because a blank read as 0 lowers the average.
- Arithmetic that a statement does itself on text stays unchecked, and the served SQL contract says so.
- The older `sum`, `avg` and `profile` leave a time out of the numbers and carry a `note` when they left a value out or read only a part of it. Filters and sorting do not change.

## Capabilities

### Modified Capabilities

- `governed-sql-queries`: the refusal, the blank rule and the unchecked arithmetic.
- `structured-collections`: the note beside a total that did not read every value whole.

## Impact

A statement that totalled text without an error now returns `QUERY_SQL_INVALID`. The caller converts the text in the statement or leaves those rows out.
The worker runs the caller's statement with one checking function around each totalled argument. SQLite's own aggregates still add the values, so a statement over numbers answers as before.
The answer, the plan and the messages show the caller's own text and never the check.
The Python engine and the Rust read engine give the same numbers and the same note.
The change stores nothing and adds no setting.
