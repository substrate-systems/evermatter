# Proposal

## Why

SQLite reads a text in `sum`, `avg` or `total` as the number that it starts with, or as 0, and says nothing.
A column that holds `1:30:00`, `45 min` or `unknown` then gives a total that looks right and is wrong.
The structured query already refuses such a total, and the SQL mode did not.
The `aggregate` option of `query_dataset`, `record_memory` and `plan_memory` also counted a time as its first digits, and never said that it had left a value out or read only a part of it.

## What Changes

- The SQL mode refuses `sum`, `avg` and `total` over a text that is not a number, names the total that failed, and gives the repair.
- The three totals skip a blank text, as the `aggregate` option does.
- The served SQL contract says what stays unchecked: arithmetic that a statement does itself on text, and `min`, `max` and comparisons over text.
- `sum`, `avg` and `profile` of the `aggregate` option leave a time out of the numbers and carry a `note` when they left a value out or read only a part of it. In a profile, `min` and `max` come from the same numbers as the sum.
- `min:` and `max:` of the `aggregate` option, filters and sorting do not change.

## Capabilities

### Modified Capabilities

- `governed-sql-queries`: the refusal, the blank rule and the unchecked reads of text.
- `structured-collections`: the note beside a total that did not read every value whole.

## Impact

A statement that totalled text without an error now returns `QUERY_SQL_INVALID`. The caller converts the text in the statement or leaves those rows out.
This holds wherever SQLite computes that total, also when nothing reads it, as in a subquery whose other columns alone are selected.
A saved view with such a total refuses each statement for which SQLite computes that total, until the view is repaired. The refusal gives the view's name and no other part of its statement. When that view is read by another view, the refusal names the inner one, because that is the one to repair.
A statement over numbers answers as before, with the same names, as long as it stays within its time limit with the check too. Only an order of rows that the statement leaves open can differ, and with it the row that a `LIMIT` without an `ORDER BY` picks.
The check costs time for each row that a total reads, more for a value stored as text than for a number. A statement that totals very many numbers stored as text can therefore pass its time limit, and it is then refused as any slow statement is.
Two rare statements that SQLite accepts are refused, because the check could change what a name in them means. The first quotes a total's own text as the name of an outer query's column, inside a common table expression or a subquery that has that total without an alias. The second orders a compound SELECT by such a name when only a later SELECT gives it. The refusal says to name the total with `AS`, and a save and a dry run give it too.
The Python engine and the Rust read engine give the same numbers and the same note.
The change stores nothing and adds no setting.
