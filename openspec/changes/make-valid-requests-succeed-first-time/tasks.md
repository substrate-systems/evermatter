## 1. Guidance

- [ ] 1.1 Add the section "A valid request succeeds the first time" to `AGENTS.md`, beside "Make correct agent behaviour the default".

## 2. Grounds

- [ ] 2.1 Add `src/evermatter/refusal_grounds.yaml` with the ground of each judged code and the list of codes that are not yet judged.
- [ ] 2.2 Add `tests/test_refusal_grounds.py` and list it in `tests/pr_guard_modules.txt`. Show that it fails for a code without a ground and for a longer list.

## 3. Counting

- [ ] 3.1 Read the outcome of a call from its structured result in one function that the MCP and the REST surfaces share.
- [ ] 3.2 Count the end of an accepted save once, also after a restart.
- [ ] 3.3 Show with tests that a failed, an accepted and an unconfirmed save are not counted as `done`.

## 4. Readings

- [ ] 4.1 Read a column of a collection that has one meaning in `query_records`, and name the column that was used.
- [ ] 4.2 Return what fits from each read that refuses for size today.
