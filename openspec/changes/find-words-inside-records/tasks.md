# Tasks

## 1. Cases first

- [x] 1.1 Write the engine-neutral cases (collections, rows, turn, expected entries) and a Python runner. Show which fail on main.
- [x] 1.2 Add ordinary turns that name nothing in Records, in more than one language, with a pasted link, a time and an ordinal, against a vault with many pages and one with few. Require no entry reached by words, and count those that remain before release.
- [x] 1.3 Test the summary, the limits and the next step of a recall that finds only a row, also when it runs out of time and when a weak route reached the collection too.

## 2. The index

- [x] 2.1 Read a collection into the index and record the state that was read.
- [x] 2.2 Read only changed rows when the change log names them all. Test insert, update, retract, manifest revision, import without named rows, restored store, deleted file and a pass that is cut.
- [x] 2.3 Run the pass at service start, after a commit and after a reply that was behind, in the lease holder only.
- [x] 2.4 List the file in the sidecar registry and the reserved paths.

## 3. Recall

- [x] 3.0 Write the matching rules as pure functions, hold them to the shared cases and to properties over generated rows, and prove that narrowing never changes a result.
- [x] 3.1 Give the rules their page counts and the rows that the index narrows.
- [x] 3.2 Read matching rows by row id through the governed reader, check them again, and put them first.
- [x] 3.3 Count them as found, state the matched words, give the call that returns every match, state the missing coverage, correct the sentence about newest rows, and leave the next step alone.
- [x] 3.4 Keep the reply of every caller but the unrestricted owner unchanged.
- [x] 3.5 Put the lookup and the index behind `EVERMATTER_RECALL_RECORD_WORDS`, off by default, and show that every reply with the setting off is the one without this change.

## 4. Proof and delivery

- [x] 4.1 Measure recall time, also for a turn that fills both word bounds, the pass and the file size at the bounds, before and after.
- [x] 4.2 Ask eight questions of the shape of the cases on two real models with and without the change, one draw each.
- [ ] 4.3 Build the Rust side and run the same cases there.
- [ ] 4.4 Merge the switched-off Python side after independent review and CI.

## 5. Switching on, a later delivery

- [ ] 5.1 Change the default of `EVERMATTER_RECALL_RECORD_WORDS` to `on`, once the Rust side answers the same cases where it serves recall. Then release and check the installed service.
- [ ] 5.2 Add to `references/planning-records.md` of the shipped skill, after the sentence on cut rows: "An entry with `matched` puts the rows that hold words of the turn first. Nobody checked that they fit the question, so read them before you use them. When `reached_by` is `words`, it holds only such rows: never read it as the whole collection."
- [ ] 5.3 Add to `references/recall.md`, after the sentence on the `records` block: "For the owner it also finds rows that hold a distinctive word of the turn. `limits` says when that check was not finished, and, when recall found nothing, that lists kept in files and very large collections are never checked this way." Name such rows in the comment on the `records` block in `activation-conventions.yaml` too.
- [ ] 5.4 Add the user note, titled "Memory finds words inside your records": "When you mention something by a name that stands only inside a record, such as a brand in your equipment list, your assistant now gets that record from most lists without knowing which one it is in."
- [ ] 5.5 Synchronise the requirements and archive the change.
