# Tasks

## 1. SQL mode

- [x] 1.1 Refuse `sum`, `avg` and `total` over a text that is not a number, also in a window, a common table expression and a saved view.
- [x] 1.2 Skip a blank text in each total.
- [x] 1.3 Read only the rows that a total's own FILTER keeps, and leave each name of the caller's as it is.
- [x] 1.4 Name the total that failed, or only the saved view that holds it.
- [x] 1.5 Compare random statements over numbers with plain SQLite in the tests.
- [x] 1.6 Refuse a name whose meaning the check could change at a save and a dry run too.
- [x] 1.7 State the refusal and the unchecked reads of text in the served SQL contract.

## 2. The `aggregate` option

- [x] 2.1 Leave a time out of `sum`, `avg` and `profile`, and add the note in the Python engine and in the Rust read engine.
- [x] 2.2 Take the `min` and `max` of a profile from the numbers of its sum.
- [x] 2.3 Describe the note in the `query_dataset` docstring and regenerate the files that carry it.

## 3. Delivery

- [ ] 3.1 On the pull request, before the merge, confirm that the native parity job passed.
- [ ] 3.2 Before the merge, ask a real model for a total over a column of lengths as text, three times without this change and three times with it, in turn. Record how many answers were right, and how often the first statement converts with CAST or arithmetic, which this change does not check.
- [ ] 3.3 After the merge, synchronize this delta into the canonical specs and archive the change.
