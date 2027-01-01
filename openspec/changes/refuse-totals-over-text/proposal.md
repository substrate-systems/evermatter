# Proposal

## Why

SQLite reads a text in `sum`, `avg` or `total` as the number that it starts with, or as 0, and says nothing.
A column that holds `1:30:00`, `45 min` or `unknown` then gives a total that looks right and is wrong.
The structured query already refuses such a total, and the SQL mode did not.
The `aggregate` option of `query_dataset`, `record_memory` and `plan_memory` also counted a time as its first digits, and never said that it had left a value out or read only a part of it.

## What Changes

- The SQL mode refuses `sum`, `avg` and `total` over a text that is not a number, names the kind of total, and gives the repair. `avg` also refuses a blank text, which SQLite would count as 0.
- The worker first runs the statement with three functions of its own in place of these totals. It then runs the caller's statement, unchanged, on SQLite's own functions, and answers with those rows. The look can refuse a statement, but it can never change an answer.
- The look gets a third of the time that is left. When it does not finish, or read other rows than the answer, the reply carries a `note` that the totals were not checked, with a search for the text.
- Python's window functions end the process on a frame without a row. So the look also leaves out a statement with a window total when one of the words `FILTER`, `EXCLUDE`, `PRECEDING` or `FOLLOWING` stands anywhere in it or in a saved view that it reads, outside a frame that holds the current row. Its reply carries the same note. A running total and a moving average are looked at.
- The served SQL contract says what stays unchecked: arithmetic that a statement does itself on text, and `min`, `max` and comparisons over text.
- `sum`, `avg` and `profile` of the `aggregate` option leave a time out of the numbers and carry a `note` when they left a value out or read only a part of it. In a profile, `min` and `max` come from the same numbers as the sum.
- `min:` and `max:` of the `aggregate` option, filters and sorting do not change.

## Alternatives

- **A check written into the caller's statement.** Built and dropped. It had to read SQLite's grammar and names, and reviews kept finding valid statements whose answer it changed.
- **A count of the text values in each column read.** It fires on each name and id column, and the wrong total still comes back.

## Capabilities

### Modified Capabilities

- `governed-sql-queries`: the refusal, the look before the run and the reads of text that it does not cover.
- `structured-collections`: the note beside a total that did not read every value whole.

## Impact

A statement that totalled text without an error now returns `QUERY_SQL_INVALID`, or carries the note when the look could not cover it. The caller converts the text in the statement or leaves those rows out. This holds wherever SQLite computes that total, also when nothing reads it.
A saved view with such a total refuses each statement for which SQLite computes that total, until the view is repaired. The refusal says where the total can stand, in the statement or behind it in a saved view, and shows nothing of a view.
A statement that names a total runs twice, and the look costs several times the statement itself, most for numbers that are stored as text. A statement that needs more than two thirds of its time limit can now be refused for its cost. A balance that takes a `total` over no row away carries the note, because Python gives NULL there. A statement that names no total runs once.
An average in SQL refuses a blank text, and the `aggregate` option leaves it out, as before.
The Python engine and the Rust read engine give the same numbers and the same note for the `aggregate` option.
The change stores nothing and adds no setting.
