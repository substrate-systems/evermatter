# Proposal

## Why

SQLite reads a text in `sum`, `avg` or `total` as the number that it starts with, or as 0, and says nothing.
A column that holds `1:30:00`, `45 min` or `unknown` then gives a total that looks right and is wrong.
The structured query already refuses such a total, and the SQL mode did not.
The `aggregate` option of `query_dataset`, `record_memory` and `plan_memory` also counted a time as its first digits, and never said that it had left a value out or read only a part of it.

## What Changes

- The SQL mode refuses `sum`, `avg` and `total` over a text that is not a number, names the kind of total, and gives the repair. `avg` also refuses a blank text, which SQLite would count as 0.
- The worker first runs the statement with three functions of its own in place of these totals and throws the rows away. It then runs the caller's statement, unchanged, on SQLite's own functions. The look can refuse a statement, but it can never change an answer.
- A statement with a window total whose frame can be empty is not looked at, because Python's window functions end the process there. Its reply says so in a `note`.
- The served SQL contract says what stays unchecked: arithmetic that a statement does itself on text, and `min`, `max` and comparisons over text.
- `sum`, `avg` and `profile` of the `aggregate` option leave a time out of the numbers and carry a `note` when they left a value out or read only a part of it. In a profile, `min` and `max` come from the same numbers as the sum.
- `min:` and `max:` of the `aggregate` option, filters and sorting do not change.

## Alternatives

- **A check written into the caller's statement.** Built and dropped. It had to read SQLite's grammar and names, and each review found another valid statement whose answer it changed.
- **A count of the text values in each column read.** It fires on each name and id column, and the wrong total still comes back.

## Capabilities

### Modified Capabilities

- `governed-sql-queries`: the refusal, the look before the run and the reads of text that it does not cover.
- `structured-collections`: the note beside a total that did not read every value whole.

## Impact

A statement that totalled text without an error now returns `QUERY_SQL_INVALID`. The caller converts the text in the statement or leaves those rows out. This holds wherever SQLite computes that total, also when nothing reads it.
A saved view with such a total refuses each statement for which SQLite computes that total, until the view is repaired. The refusal says that the total stands in the statement or its saved views, and shows nothing of a view.
A statement with a total runs twice, so it can pass its time limit where one run would not. It is then refused as any slow statement is. A statement without a total runs once.
The Python engine and the Rust read engine give the same numbers and the same note for the `aggregate` option.
The change stores nothing and adds no setting.
