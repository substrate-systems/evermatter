## 1. Guidance

- [x] 1.1 Add the section "A valid request succeeds the first time" to `AGENTS.md`, beside "Make correct agent behaviour the default".

- [x] 1.2 Answer a hook's recall over REST and the CLI with the public tools, and any other caller of these doors with the grouped spelling (`tests/test_hook_names_agent_calls.py`).

## 2. Counting

- [ ] 2.1 Read the outcome of a call from its result in one function, before the reply is shortened, and use it on each surface that counts calls.
- [ ] 2.2 Show with tests that a failed, a partial, an accepted and an unconfirmed save, a preview and a read without a requested column are not counted as `done`.

## 3. Inputs that must succeed

- [ ] 3.1 Add one test that queries a column with another case, a hyphen, a plural and one slip, and expects the answer and, for the slip, the name of the column used.
- [ ] 3.2 Add to the same test a changed letter, a changed digit, `contact` beside `contract`, two near columns and a withheld column, and expect a refusal that shows no withheld name.
- [ ] 3.3 Add a test for an unknown name among the columns to return, on a second page, as the only column, and in a filter, a grouping, a sort, a date range and an aggregate.
- [ ] 3.4 Add a test that queries the id of a row under the name that the reply shows.
- [x] 3.5 Let the six listed reads take their one field under another name, and refuse every other case (`tests/test_read_field_names.py`).
