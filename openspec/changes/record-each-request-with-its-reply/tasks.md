# Tasks

## 1. The smallest useful recording

- [ ] 1.1 The file in `native/read-engine/src/trace`: tables, mode 0600, `secure_delete`, size limit with the oldest first. Test, with a second process that reads at the same time: a phrase from a deleted record is in no byte of the file or its log. A file of an unknown version is left alone.
- [ ] 1.2 On, end, length, a clock that moves back. Tests: seven days with a restart between; a start after the day of deletion; 30 days without an end.
- [ ] 1.3 The manager names the folder in the front's start order. The file's name is registered as rebuildable state. Tests: no backup, export or search takes it.
- [ ] 1.4 The decision at arrival, the guard that hands over at every end, the bounded queue and the gaps. Tests: each early return, a broken reply, a client that leaves, a body above 2 MiB, an `/api` recall, a full queue, no room left for copies in flight, a full disk, a panic in the writer, a front that was killed; the caller's bytes are equal in each.
- [ ] 1.5 The places of credentials, with one file of examples for Python and the core. Tests: a long recall with ranges of dates and order numbers stays unchanged; an event stream; a key at the start of a line inside a tool's reply, once whole and once cut; a body cut inside a key.
- [ ] 1.6 Who called: the worker's answer with the kind of credential and a stable id, the program that answered from the front itself, then the table of D3. Tests: the owner's key gets no read from the core that it did not get before; no answer holds a key, a token or a hash of one; owner, another person, not established; no worker, with a credential confirmed a minute ago, eleven minutes ago and never.
- [ ] 1.7 `evermatter recording list`, `show` and `delete`. Test: it cannot switch the recording on.

## 2. First proof, before the page is built

- [ ] 2.1 On a private copy of a vault: one real conversation that went wrong is repeated with the recording on (the test writes the switch into the copy's file, since the page comes later), and its owner says from `show` what the agent got and missed. If that does not help, stop and change this design.
- [ ] 2.2 A unique phrase is in the recording and in no log, metric, error report, ledger, search, recall, export or backup.
- [ ] 2.3 The same calls with the recording off, on and off again: no difference in any reply, and no slower call beyond the spread of the two runs without it.
- [ ] 2.4 A cell refuses the addresses and shows no switch.
- [ ] 2.5 Write down which name of a conversation each client really sends; group by it, else as a marked guess.

## 3. The switch and the page

- [ ] 3.1 The addresses, the owner check and the two steps. Tests: a connected client's token, a derived token, a Cloudflare Access sign-in, another origin, a used and an old number are all refused.
- [ ] 3.2 The page: the warning for each length, conversations, one call, failed calls, gaps, delete one, delete all. The status says that a recording runs.
- [ ] 3.3 Independent review that covers privacy, then the release of requests and replies, with documentation and a user note.
- [ ] 3.4 The owner finds one real failed conversation on the page within one minute.

## 4. The reasons

- [ ] 4.1 The collector and the enum in recall's own code, agreed with its owner; the worker passes the record's id on, and the engine writes them under it. Tests: a guest's recall and a compared copy leave no reasons.
- [ ] 4.2 Tests with an invented vault: one candidate for each reason; the same line lost once in the match and once in the room gives two different records.
- [ ] 4.3 A recall that Python answered, and one whose reasons were lost, say "reasons not recorded".
- [ ] 4.4 One invented loss, followed on the page from the question to the row, its stage, its reason and the next call.
- [ ] 4.5 The comparison of 2.3 again, for recall.

## 5. Closure

- [ ] 5.1 Write the change for a Cloud cell from the list in the design, with the price of its parts.
- [ ] 5.2 Synchronise the specification and archive this change.
