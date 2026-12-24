## 1. Piece 0: the checker, one release before any removal

- [x] 1.1 Write failing tests for a removal event on plain rows, typed rows, an imported row with its original, an imported event whose original text is cut, two removals in one event, a split list and the store's copy; for a cut row that is then updated or retracted, a retracted row, two removals on one row and a description with many events under it; and for the refusals: history changed without a removal, a mark that no removal event stands behind, a named event changed later, the newest removal taken away, a description changed without a removal, and an older program on a migrated store with and without a removal.
- [x] 1.2 Add the missing proofs: a large collection, a cut-off at every step, planning collections and imported collections that brought their own history.
- [x] 1.3 Define the fixed list behind the new check number and its format number, and prove that an added column or another value form keeps an old removal valid.
- [x] 1.4 Add the schema step: store version number and compatibility ids. No history trigger changes for good.
- [x] 1.5 Teach every history check (cold, from a watermark, inspect, published copy) to accept a named event or description under its newest removal, and to check every neighbour event against the stored numbers. With a removal, prove also that an event's number reads each stored version, description and source.
- [x] 1.6 Decide and record whether the schema step needs an entry in `infra/contracts/upgrade-barriers-v1.json`, as `CONTRIBUTING.md` requires: it needs none (Migration Plan, step 1).
- [ ] 1.7 Get two independent reviews and release with no visible change.

## 2. Piece 1: find

- [x] 2.1 Build twenty invented forget cases, an invented family and a generated memory of a thousand pages. No model run is needed here.
- [x] 2.2 Write failing tests for the walk of the searched folders, the helper folders in the user's cache among them, the unpacking of JSON, base64 and gzip, and the letter comparison with NFC and the file-name form.
- [x] 2.3 Build the three lists, the parts of fifty with the count not read and the call for the next part, and the count of files not checked.
- [x] 2.4 Serve it to the owner with full access only, with one refusal for everyone else.
- [x] 2.5 Keep the wordings out of the past-search list, the save queue, the logs and the stored replies and claims.
- [x] 2.6 Put the choosing steps and the strongest allowed answer in the reply and in the generic skill scaffold.
- [x] 2.7 Read what cannot be rebuilt first and rows one at a time, list what can be built again once, say in the reply when the search is not complete, and let the next call read on from the last place read. Prove it with a file that takes longer than one call, and prove that the lists of all calls together equal those of one search without a limit.
- [x] 2.8 Give the found list in parts of 64 KB with the passage that holds the words, put what else a version, recap, row, save or draft says into the list to read, keep every reply under the limit, and let a call fetch one place in full.
- [x] 2.9 Let the owner module declare a field or file whose text is not for a reply, and prove one invented secret for each such store beside words that are shown, the settings of a version control tool, a `.env` file, a page version that is shown and one whose page is closed, a shared store with one memory, with two, and with two state roots, and a moved memory folder.
- [x] 2.10 Compare each row by its decoded values, for every field type and row form, and count a store's own keys as read.
- [x] 2.11 Look over all files once more before a search ends, judge every text by the present place of its page or collection, and let no stored file end a search.
- [x] 2.12 Compare by whole words what no reply ever shows, prove that a token cannot be guessed letter by letter, tell the ways out of a text that a closed folder hides, claim after a removal only the marked places, and say in the inspection what a history no longer proves.
- [ ] 2.13 Get two independent reviews.

## 3. Piece 2: remove

- [ ] 3.1 Settle what happens to encrypted copies before the code that depends on it.
- [ ] 3.2 Write failing tests for the refusals without a list, with an overtaken list and of a thing marked whole that was shown by passage only, and for a removal that its own changes or a grown log do not stop.
- [ ] 3.3 Carry a standing review decision in the write of every page whose text, links or name change, and let a page lose its last connection or semantic unit. Cut pages and every version, compute the version numbers again and name what is lost, the origin notes of a cut Source among it.
- [ ] 3.4 Delete the named whole things with their history, through the bin so that the proof of a deletion holds, and empty that bin entry in the same removal; prove a stop between the two. Give such a page a path without the words first when its path holds them, never one that a reader can see who could not see the old one; prove it with an access rule on the folder and one on the file name, and wait for an unfinished deletion before its bin entry goes. Remove Sources with a custody record through `sources.erase` where it accepts them, rename pages whose title or file name holds the words without recording the old path, and replace links to deleted pages.
- [ ] 3.5 Cut the record store: current rows and the current description by a new version, older ones and retracted rows in place under a removal event in one transaction that lifts and restores the update triggers and compares the trigger set; make a marked number, date or choice empty where the collection allows it, and name the row where it does not; compact, empty the journal and write the copy again.
- [ ] 3.6 Clean imported originals, the row archive, store pages and, after its followers have passed, the page journal, and build derived files again.
- [ ] 3.7 Handle the bin, corrected texts and unapplied media text; hand over the person's confirmation for failed saves, wait for saves under way, and replace the text of stored replies with their check values. Leave declared secrets and the entries of another memory, and clean a shared entry only when the call marks it.
- [ ] 3.8 Call each search store's cleaner, wait for all, stop a builder that read before the cut from publishing, and compact the search files.
- [ ] 3.9 Handle saved originals and their text, copies in separate stores, uploads and downloaded links, and keep and name an original that feeds a derived collection.
- [ ] 3.10 Change the sentence that teaches assistants never to rewrite or delete raw material, so that they do not refuse a removal that the person asks for. Name every place that is not cleaned, faces and voices with their commands among them, and everything that is not removed, and keep the answer within its allowed claim.
- [ ] 3.11 Continue a cut-off removal, and prove the same end state after a stop at every step.
- [ ] 3.12 Measure the search and the compacting on the large generated memory.
- [ ] 3.12a Take the marks in a first call that changes nothing and shows what goes, stays and is lost, and act only on a second that names that reply. Leave the files of a closed or write-protected folder as they are and name them before the yes; refuse to delete whole what may not go whole, also where a closed folder hides it; name each found place left unmarked, and each loss before the yes; keep the marks of a removal until it is done; compact every database that it took words from.
- [ ] 3.13 Run the acceptance points (every line of the table in `design.md`) on the forget cases, the invented family and the large memory, in each storage kind still in use.
- [ ] 3.14 In the pull request that takes over the store cleaning, replace the sentence of `erase-captured-source-in-store` that forbids compacting and mark there the tasks that moved here.
- [ ] 3.15 Check the write-back: run the twenty forget cases to the end with an assistant and count the replies, recaps and notes that write the words back. State the models, the runs and the cost before the run. If any case writes them back, change the reply text and run again before release.
- [ ] 3.16 Add the user note and get two independent reviews.

## 4. Piece 3: logs, receipts, journals, past searches and restore

- [ ] 4.1 Write failing tests for the activity log, its archives, the index files, correction and import receipts, pointer-write records with their operation maps, and review decision reasons.
- [ ] 4.2 Clean those places so that only the words change. For the reason of a review decision, write its new numbers and those of the prepared slot in one batch, and prove an edit of the page afterwards.
- [ ] 4.3 Cut recap journals, compute their numbers again and refuse the next step of a recap in progress.
- [ ] 4.4 Delete past-search lines that hold the words.
- [ ] 4.5 Say after a restore which removals may be back.
- [ ] 4.6 Run the acceptance points again, add the user note and get two independent reviews.
- [ ] 4.7 Sync the deltas into the current specs and archive this change.
