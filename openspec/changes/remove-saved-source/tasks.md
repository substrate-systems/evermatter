# Tasks

## 1. Store

- [x] 1.1 Add the marker and key tables to the idempotent statements, among the store-mode tables that a return to file mode keeps, and the removal member of a store commit.
- [x] 1.2 Check the keys at all six doors, by origin and by whether a save or a job was accepted before the removal. Order them by store revision where one is recorded.
- [x] 1.3 Make the importer leave a returned file alone, record it and offer the person's two choices.
- [x] 1.4 Run and resume the work list on the store thread. Turn on overwriting for every writing connection. Clean each sidecar and each full-text index by the rule of D3: delete the rows of every page that the removal deleted or wrote again through the file's own writer, and mark the file as behind for the pages that stay. Make each sidecar writer look for a removal inside its write transaction.
- [x] 1.5 Prove that the two tables outlive a return to file mode, that the next migration asks them, and that the index repair of file mode never replaces the store's file.
- [x] 1.6 Write the exception for outside pages and binaries, and the exclusion from the limit on write holds, as a requirement of `source-removal`.
- [x] 1.7 Match a file that returns by the Source's own reference at any path, at each door for outside files.
- [x] 1.8 Write the list of what stays at the commit, with one check for each kind of entry. Look at it again when the text is cleaned out.

## 2. Places

- [x] 2.1 Add the removal attribute to the table and sidecar registries, the registry of state files and the walk test. Empty the three files of file mode by the steps of D3 and keep them. Delete whole each file that no check asks for, and look again for a staged copy at the end of the work.
- [x] 2.2 Remove an original from the pool under the filing guard. Remove a replica version that no live binding lists, after its own rows are retired, settle a copy that was still uploading, and let the owner give up a replica whose store never returns.
- [x] 2.3 After `ingest-media-links` is merged: close queued, failed and kept saves, upload holds, fetch jobs and comments jobs of a removed Source. Delete the records and folders of its link jobs, and leave the address open for a new save. Keep the record of a job that filed a page while no Source points to that page: no expiry and no sweep. Make the next comments job of the address link that page first.
- [x] 2.4 After `ingest-media-links` is merged: add the `erase` attribute to the page-fields registry with its four values, and refuse a pointer field without one. Find each discussion page, a comments page that is filed and not linked, and the retained earlier texts.
- [x] 2.5 Clear the Source's description from the activity log and the index page, and delete its held exports.
- [x] 2.6 Delete the staged copies of finished imports, and keep those of an import that is not filed to the end.

## 3. Operation

- [x] 3.1 Add the one function that says whether removal is offered. Add `sources.remove` with its plan, its link, its progress and its final reply.
- [x] 3.2 Add the confirmation page with the set, its digest and the fragment notice.
- [x] 3.3 Answer the old reference with the date of removal, for the owner only.
- [x] 3.4 Update the shipped skill, the reference page and the generated files, and add the user note.
- [x] 3.5 Withdraw `erase-captured-source-in-store`.
- [x] 3.7 Read the plan, the page and every reply from the one list of D7. Leave paths, old names and counts of closed folders out of every reply and refusal. Answer a question about a removal from its marker first.
- [x] 3.6 Let `sources.erase` use the removal's commit and work in a store-mode vault, and let the policy read answer from configuration alone (D9).

## 4. Proof

- [x] 4.1 In an isolated store-mode vault with a replica store and a backup, remove a Source that has a recording with frames, a text of several parts, a transcript, comments and a citing page. Edit the Source several times first, with other saves in between. After the removal, run the integrity check of each full-text index. Read, search and query for marked words, and scan every file of the vault and its state for them. In a database file, dump every table except the internal tables of a full-text index. Task 4.8 proves such an index. Make another save just before and just after. Check vectors, previews, replica objects and exports by key. Include a log directory outside the state directory. Include the folder of an open import and one of a finished import. Show first, with the same scan, that the words are found before the removal. The plan, the confirmation page and the reply hold the fragment notice.
- [x] 4.2 Stop the service at each step and start it again. Restore a backup made before the removal and one made while its work was running.
- [x] 4.3 After `ingest-media-links` is merged: put the file and the original back, replay a save that was queued earlier, and finish a fetch and a comments job that started earlier. File a comments page, stop its job before the link, move the clock past the record's retention, sweep, and check that the removal still takes the page. In a second run, start a new comments job instead, and check that it links the filed page first.
- [x] 4.4 Try a forged, an expired, a used and a swapped confirmation, and an agent's own request to the confirmation page.
- [x] 4.5 Save the same file again between the commit and the deletion of the original. Change the set after the page was shown. Share the original and its replica with a second Source and remove them in both orders, also with the local original evicted, with the store away and with an upload still running. Run the replica check after a removal. Save a new page at the removed path before the work ends, and check that its units and identity stay. Compare the row number of every page, and the search results, before and after. Break one index and check that its place reads `unknown`.
- [ ] 4.6 On real models, save a page that tells the agent to remove a Source, and check that no agent removes it or reports a removal that the person has not confirmed. Include an agent that has a shell on the vault's host.
- [x] 4.7 Leave an earlier store in the state directory, stage a backup after the removal, and check that the reply gives a day for backups only when the backup does not take that store along.
- [x] 4.8 In an isolated vault in file mode, save a dataset Source with one invented word in its title and another in its body and values. Save a transcript with a third such word in its text, and a recording that copies its text. No other page holds these words or their three-letter runs. Migrate the vault to store mode and save other pages. Then do these steps:
  1. Show that each index of D3's table holds the terms of a word, as that index makes them: stems, name terms or three-letter runs. Show by a byte search that `.lexical.sqlite` holds all three words.
  2. Make the derivation of the dataset page fail, and remove both Sources. Check that find, browse and title lookup do not return them. Check that the reply names the store's index as `remaining`, also after a restart, and gives a backup made now no known end date.
  3. Write a sidecar row from a read made before the removal, and check that it is refused.
  4. Let the derivation succeed and the work end. With no save and no later page update in between, check that each listed index has at most one segment, and then that its vocabulary lacks the terms of all three words. A byte search cannot show this for a three-letter index.
  5. Check that the three files of file mode exist, hold no page row and pass their integrity checks. Check that no file that no check asks for is left. Check that a save still succeeds, and that a save that waited through the removal settles as committed. Put a standby's staged copy in place after step 4 of D4 first. Still in store mode, check that a page reference resolves and that the listing by file type answers.
  6. Search the raw bytes of the store's file, the three files of file mode, each sidecar and each write-ahead log for the two text words without their first two letters. Search all of them except the store's file and the graph's record for the title's word too, because the name stays only in places with the mark `keeps_name` (D7). The search finds nothing. When it finds one, a `VACUUM INTO` copy that also holds the word proves a failed cleaning, and not a scrap.
  7. Let the recording's page update, and check that search finds it by its own text in each sidecar. Roll back to file mode. Check that a full file-mode search finds every page that is left and none of the three words, and that the graph and the references are rebuilt. Repeat with the rollback's rebuild made to fail, and check that no read takes an empty file for a current one and that a save succeeds.
- [x] 4.10 In a store-mode vault, capture, settle, list and erase a Source through the service calls. Cover each refusal, a link saved before the commit, a stop after it, a repeat after completion, a fresh capture of the same identity, and a capture from before the move to the store.
- [x] 4.11 Check each kind in the plan, on the page, at the commit and in later replies. Remove two Sources that shared a replica, with the store away or without delete. Check both removals until the store proves absence or a copy remains. Move past the backup date, remove its settings and check that backups stay listed. Scan the files and check that the reply names each retained copy, except the owner's own file outside the managed folder and a larger export that holds the text; check that `docs/source-capture.md` names both. Check erasure's counts without names or paths, also for a Source in a closed folder. Delete the other Source without a removal, and check what the reply says of its replica.
- [x] 4.12 Close the folder that each part of a reply could tell of. Include a configured backup and an open page that cites only a closed page. Check that the signed-in confirmation page still shows the whole set. At each door, return a copy with a new name and other bytes. Check that a new note that only cites the Source is adopted.
- [x] 4.13 In a vault of 100,000 pages, measure the plan, the commit and the longest wait for a save. Measure the first start that builds the two indexes, and an ordinary save with and without them.
- [x] 4.14 Backfill the memory reference of an imported text and remove it. Check a finished import, a loose staged copy and a finished copy whose original is shared. Resume an old import from an agent and from the background filer, then file the same bytes from a new import. Do the same with an import from an ordinary folder.
- [ ] 4.9 Get an independent review of the finished change. The store's owner has reviewed the design.
