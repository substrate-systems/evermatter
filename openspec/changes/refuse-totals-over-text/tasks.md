# Tasks

## 1. SQL mode

- [x] 1.1 Refuse `sum`, `avg` and `total` over a text that is not a number, also in a window, a common table expression and a saved view.
- [x] 1.2 Skip a blank text in `sum` and `total`, and refuse it in `avg`.
- [x] 1.3 Read only the rows that a total's own FILTER keeps, and leave each name of the caller's as it is.
- [x] 1.4 State the refusal and the unchecked arithmetic in the served SQL contract.

## 2. Older aggregate

- [x] 2.1 Leave a time out of `sum`, `avg` and `profile`, and add the note in the Python engine and in the Rust read engine.
- [x] 2.2 Describe the note in the `query_dataset` docstring and regenerate the files that carry it.

## 3. Delivery

- [ ] 3.1 After the merge, confirm that the native parity job passed, then synchronize this delta into the canonical specs and archive the change.
