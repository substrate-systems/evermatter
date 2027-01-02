# Tasks

## 1. The file and its limits

- [ ] 1.1 `trace/store.rs`: the file, its tables, mode 0600, `secure_delete`, size limit with the oldest first. Test: a phrase from a deleted record is in no byte of the file or its log.
- [ ] 1.2 `trace/state.rs`: on, end, kind, a clock that moves back. Tests: seven days with a restart between; a start after the day of deletion.
- [ ] 1.3 Register the file's name in `reserved_paths.py` as rebuildable external state, and in the excluded names of `cell_backup.py` and cellctl. Tests: no backup, export or search takes it.

## 2. From the call to the record

- [ ] 2.1 `trace::wants` and the hand-over in `front/record.rs`; bounded queue; gaps by cause. Tests: full queue, full disk, a panic in the writer; the caller's bytes are equal in each.
- [ ] 2.2 Masking and the closed list of headers. Test: each known credential form, in a request and in a reply, in a nested value.
- [ ] 2.3 The caller: the worker's answer to the front's question, then the table of D3. Tests: owner, another person, not established.
- [ ] 2.4 Conversation by the client's own name, else a marked guess.

## 3. The reasons

- [ ] 3.1 The collector and the enum in recall's own code, with the recall owner.
- [ ] 3.2 Tests with an invented vault: one candidate for each reason; the same line lost once in the match and once in the room gives two different records.
- [ ] 3.3 A recall that Python answered says "reasons not recorded".

## 4. The switch and the page

- [ ] 4.1 The addresses, the check of the owner, the two steps. Tests: a connected client's token, an upload token, a request from another site, a used and an old number are all refused.
- [ ] 4.2 The page with the warning, the conversations, one call, the gaps and the delete button.
- [ ] 4.3 `evermatter recording list` and `show`. Test: no option switches it on.
- [ ] 4.4 Deletion with a page, at once and after a stop. Test: the page's text is in no byte of the file.

## 5. Proof on an owner's machine

- [ ] 5.1 A unique phrase is in the recording and in no log, metric, error report, ledger, search, recall, export or backup.
- [ ] 5.2 Replay one invented loss from the request to the next action: the page leads from the question to the row, its stage and its reason within one minute.
- [ ] 5.3 The same calls with the recording off, on and off again: no difference in any reply, and no slower call beyond the spread of the two runs without it.
- [ ] 5.4 One real conversation that went wrong, found and explained by its owner on the page.

## 6. A cell

- [ ] 6.1 Agree the price of the second volume, and of the memory for reasons.
- [ ] 6.2 The second volume without snapshot and outside the backup, only for a cell whose owner wants it. The switch is offered only when it is mounted.
- [ ] 6.3 The phrase test between two cells, with a backup and a snapshot taken while the recording is on.
- [ ] 6.4 The switch for every owner, one day after 6.3 has passed in the first cell.

## 7. Delivery

- [ ] 7.1 Documentation of the page and a user note.
- [ ] 7.2 Independent review that covers privacy and the separation of owners.
- [ ] 7.3 Synchronise the specification and archive the change.
