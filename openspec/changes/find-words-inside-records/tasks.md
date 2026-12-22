# Tasks

## 1. Cases first

- [ ] 1.1 Write the engine-neutral cases (collections, rows, turn, expected entries) and a Python runner. Show which fail on main.
- [ ] 1.2 Add ordinary turns that name nothing in Records, and require no entry reached by words.

## 2. The index

- [ ] 2.1 Build the index file from the store, with `names` and `words` stems for each row.
- [ ] 2.2 Follow the change log: insert, update, retract, manifest change, restored store, deleted file.
- [ ] 2.3 Run it as a background worker that yields to foreground work.
- [ ] 2.4 Delete the file when data is erased, and register the file with the sidecar registry.

## 3. Recall

- [ ] 3.1 Choose the turn's distinctive words and the collections they reach.
- [ ] 3.2 Read matching rows by row id through the governed reader, and put them before the newest rows.
- [ ] 3.3 State the matched words, the missing coverage and the follow-up query.
- [ ] 3.4 Leave the block unchanged for every caller but the unrestricted owner.

## 4. Proof and delivery

- [ ] 4.1 Measure recall time, build time and file size at 100,000 rows, before and after.
- [ ] 4.2 Ask the case questions on real models with and without the change.
- [ ] 4.3 Port the lookup to the Rust engine and run the same cases there.
- [ ] 4.4 Independent review, CI, merge, release and the installed check.
- [ ] 4.5 Synchronise the requirements and archive the change.
