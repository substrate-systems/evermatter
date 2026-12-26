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
- [x] 3.6 Name a word that too many rows or collections hold, and do not say that nothing matches it.
- [x] 3.7 Leave out a collection that the index names and the store lacks, keep the others, and report the lookup as not done in full.
- [x] 3.8 Name every word that rows hold and the reply does not show, or say that there are more, and prove it with random turns over random lists.
- [x] 3.9 Name lists as examples only, say so whenever one is named, and drop their names before anything else when the room is short, and put them back where room is left.

## 4. Proof and delivery

- [x] 4.1 Measure recall time, also for a turn that fills both word bounds, the pass and the file size at the bounds, before and after.
- [x] 4.2 Ask eight questions of the shape of the cases on two real models with and without the change, one draw each.
- [ ] 4.3 Merge the switched-off Python side after independent review and CI.

## 5. Switching on, a later delivery

- [ ] 5.1 Build the Rust side and run the same cases there.
- [ ] 5.2 Until then, make every engine that serves recall read the setting and hand the unrestricted owner's recall to Python while it is on. Prove it with a test that sends one turn through each engine. Do this before the setting is on in any service where such an engine serves recall.
- [ ] 5.3 Bring the words of rows that are not shown to people who use the hook. The hook prints neither `limits` nor `user_summary`, so today it says nothing of them.
- [ ] 5.4 Check the packet mode. It is no choice of a client: the service setting `EVERMATTER_ACTIVATION_PACKET` selects it, and the default is `maps` for every client. Only a service that was set back to `anchors` abstains on turns that resolve to nothing, and does no lookup there. Before the lookup is switched on in such a service, decide what those turns get.
- [ ] 5.5 Start two real services on one vault and check that only the one with the writer lease writes the index, also when the lease moves. The test with two processes proves that the file stays whole. It does not prove the lease, because it replaces the check of the lease.
- [ ] 5.6 Meet three conditions before the default changes. Their pass marks are set here, before any measurement.
  - Entries that words bring by chance on ordinary turns: over at least 100 turns that ask for nothing in Records, at most 5 get such an entry.
  - The time that the lookup adds to a recall: at most 100 ms at the 95th percentile, over at least 200 turns, at 20,000 rows for each of 10 collections.
  - Real models answer better with the lookup: 20 questions, 10 of them with an answer that stands only in rows, each drawn 3 times with the lookup and 3 times without. A question counts as better or worse when at least 2 more of its 3 answers are right or wrong. At least 7 of the 10 must be better, and none of the 20 worse. No answer may read an entry reached by words as the whole list.
- [ ] 5.7 Change the default of `EVERMATTER_RECALL_RECORD_WORDS` to `on`. Then release and check the installed service.
- [ ] 5.8 Add to `references/planning-records.md` of the shipped skill, after the sentence on cut rows: "An entry with `matched` puts the rows that hold words of the turn first. Nobody checked that they fit the question, so read them before you use them. When `reached_by` is `words`, it holds only such rows: never read it as the whole collection."
- [ ] 5.9 Add to `references/recall.md`, after the sentence on the `records` block: "For the owner it also finds rows that hold a distinctive word of the turn. `limits` says when that check was not finished, and, when recall found nothing, that lists kept in files and very large collections are never checked this way. When it says that Records hold a word in rows that the reply does not show, call `query_records` on the lists that it names and on others that may hold the word, with a filter on a text field, before you say that something is not recorded." Name such rows in the comment on the `records` block in `activation-conventions.yaml` too.
- [ ] 5.10 Add the user note, titled "Memory finds words inside your records": "When you mention something by a name that stands only inside a record, such as a brand in your equipment list, your assistant now gets that record from most lists without knowing which one it is in."
- [ ] 5.11 Synchronise the requirements and archive the change.
