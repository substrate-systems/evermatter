# Tasks

## 1. SQL mode

- [x] 1.1 Look for text that is not a number in `sum`, `avg` and `total` before the run, also in a window, a common table expression and a saved view, and refuse the statement.
- [x] 1.2 Refuse a blank text in an average, with the repair that leaves it out.
- [x] 1.3 Run the caller's own statement, unchanged, for the rows of the reply.
- [x] 1.4 Say in the reply when the totals of a statement could not be looked at.
- [x] 1.5 Compare random statements over numbers with plain SQLite in the tests.
- [x] 1.6 State the refusal and the unchecked reads of text in the served SQL contract.

## 2. The `aggregate` option

- [x] 2.1 Leave a time out of `sum`, `avg` and `profile`, and add the note in the Python engine and in the Rust read engine.
- [x] 2.2 Take the `min` and `max` of a profile from the numbers of its sum.
- [x] 2.3 Describe the note in the `query_dataset` docstring and regenerate the files that carry it.

## 3. Delivery

- [ ] 3.1 On the pull request, before the merge, confirm that the native parity job passed.
- [ ] 3.2 Before the merge, ask a real model for a total over a column of lengths as text, three times without this change and three times with it, in turn. Record how many answers were right, and how often the first statement converts with CAST or arithmetic, which this change does not check.
- [ ] 3.3 After the merge, synchronize this delta into the canonical specs and archive the change.
