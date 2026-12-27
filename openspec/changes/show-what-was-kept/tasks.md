## 1. The sentence after a save

- [x] 1.1 Compare a sentence that quotes the fact with the one of today on a real assistant. No gain, so it is left out (decision 1).

## 2. A search whose hits do not fit

- [x] 2.1 Try the replies of today on a real assistant with its hooks. They already lead it to leave the question open, so the sentence is left out (decision 2).

## 3. The saves of a day

- [x] 3.1 Write the head of the unit's short id into each `observe` entry of the log, bring every writer of the log to `prepend_log_entry` so that it quotes the body, with a test on a title that holds a line break, and let `vault.read_operation_log` return each entry's body.
- [x] 3.2 Read the log, the row transactions and the counts of the queued-write review for a range of days, with the table of operations and its check in the test suite.
- [x] 3.3 Add the operation with its reply, limits and refusals, in memories kept in files and in the store.
- [x] 3.4 Test closed folders, removed and moved facts and pages, rows that are gone, imports, other logins, the owner inside a read of the store, archives, bare dates, the time zone and a record that cannot be read. Test each row of the table of marks in decision 3: a queued note followed by its own call and by a corrected note, a queued fact followed by a different one, and a refused fact followed by its own call and by another change on its page.
- [x] 3.5 Measure the reply on a large made-up memory.
- [ ] 3.6 Real assistant: the proof of the design. The marks for saved items are met. Still open: an assistant with the connector alone finds the operation after a search miss.
- [x] 3.7 Check each row's admission in both storage kinds and count only readable import destinations.
- [x] 3.8 Record duplicate merges as changes and state which saves the list can miss.
- [x] 3.9 Write vault-relative headings and show uncertainty for ambiguous older headings.
- [x] 3.10 Distinguish unreadable history, missing rows and recorded removals.
- [x] 3.11 Order by instant and preserve the day of a date-only entry.
- [x] 3.12 Resume the same snapshot with a continuation, bound names and batch row reads per collection.
- [x] 3.13 Give each page and fact the release decision of a read, with tests of a rule that names the owner and of a damaged policy for plain, merged, moved, deleted, gone, imported and replaced pages.
- [x] 3.14 Put questions about the saves of a day into the gate of closed folders, over a log that holds saves in them.
- [x] 3.15 Limit an unreadable collection in files to its own rows, and follow the page of an unknown operation.
- [x] 3.16 Read the log through the record of a change of layout, with a test on a real one.
- [x] 3.17 Test that the log dates a row by the owner's day.

## 4. Delivery

- [x] 4.1 A user note for the list of saves.
- [ ] 4.2 After the release, read back each part through the connector alone, in a client without hooks.
