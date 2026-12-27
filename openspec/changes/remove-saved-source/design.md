# Design

## Context

Three things are missing, and deletion is not one of them. The store's commit already deletes a page row, and each index follows the commit's audit rows.

1. Nothing lists every place that a Source's content reaches.
2. The system brings pages back by design. When a file returns to a path that has no page, the importer adopts it as a person's restore. A queued save replays.
3. No decision that only the person can make stands before an act that cannot be undone.

Load target: a personal vault with 100,000 pages and one removal at a time.

## Shapes considered

- **Extend the service-caller eraser.** It proves removal through enrolment at capture time. Sources that a person saved have none, so it would need a census of every old copy. A new store that nobody adds to it would escape without a sign.
- **Encrypt each Source and destroy its key.** Page text, search rows and vectors are plain rows, so this covers only the original file.
- **A hard delete on the existing delete path.** One transaction, one marker, one check that every door asks, and registries of places. This is the choice.

## Decisions

### D1. The person decides, and the agent prepares

`sources.remove` takes one Source reference. It is a new operation beside `sources.erase`, which stays the service callers' own. The call changes nothing. It returns the plan and a single-use link. The plan says what goes, which pages hold copied text, which pages cite the Source, and what will stay (D7).

The person confirms on the owner's confirmation page. That page needs a fresh sign-in and refuses a request with an `authorization` header, as it does for a kept save. The page itself shows the Source's title and the set from the store, so the person does not depend on the agent's account of it. A long list, such as the frames of a video, shows its first entries and its full count. The confirmation carries a digest of the whole set and of what the store and the imports keep of it. When one of them has changed since the page was shown, the commit refuses and the page shows the new list.

There is no other way to confirm. An install without an owner sign-in has no such page, so it refuses the removal and names the sign-in as what is missing. A confirmation at a terminal was considered and dropped: a command cannot tell from its own environment whether the service has a sign-in, and an agent with a shell could type the answer.

No argument of the operation confirms it, so neither a model's mistake nor text in a saved page can. The same call with the same reference reports progress at any time.

Limit: an agent that controls the person's own signed-in browser can act as the person, and code that runs under the service's own account can write the store. Nothing in the service can tell them apart.

### D2. What one Source is

A Source needs a memory reference for removal. An imported text can lack one. Preview and apply `maintenance.backfill_ids`, then ask again. That step gives a reference to every page that lacks one.

A Source is its whole correction chain and every copy of those pages, also in Trash, found by reference. Other pages belong to it or hold its content. The page-fields registry says how, through a closed attribute `erase` on each pointer field:

- `with-parent`, on `part_of`, `parent_media` and `container_member`: the page goes with the page it names. This covers the further parts of a long text, each frame of a video with its own original, and each member of a container. A part is found by its path, as its readers find it.
- `with-last-owner`, on `discussion`: each page that the field names goes with the Source, unless another Source points to it. A Source can name several, one for each date.
- `copied-text`, on `text_from`: the recording's page holds a transcript's words. That text is cleared, and the recording stays.
- `stays`, on every other pointer field, such as `ingested_into` and `transcripts`: no page goes because of it.

The set is the closure over these links, with the retained earlier texts of each page (`compiled_history`). The commit reads it again in its own transaction, Trash included. The schema refuses a pointer field without a value, so a change that adds a pointer field also decides what a removal does with it. Removal reads the shipped entries, also one that a vault has retired. Code branches on these four values and never on a field name. A page that quotes the Source in its own words belongs to the person. It stays as written and the reply names it.

**Records rows stay as written too.** A row that cites the Source is the person's own statement, also when an agent took its words from the Source. The marker keeps the collection and the rows. The plan, the page and the reply name the collection and count its rows. The store knows a citing row by its source, in any of the row's versions, or by a link field that holds the Source's reference. It has no index of a link that is written as a path or a title, or that only an earlier version holds, so such a row is not counted.

A comments page can be filed and not linked yet. Its job's record names the file before the job files it, and is then the only pointer to the page. So the commit also reads that record while it holds the store. Such a record does not expire, also when its job has failed. No sweep deletes it until a Source points to the page or the page is gone. The next comments job of the address links that page first, and only then writes its own name into the record.

A comments page can be removed alone. Its Source stays, so that removal writes no key for the saved address and closes no job of it.

### D3. One commit is the point of no return

The marker and the keys are tables in the store's own file, so one commit covers the deletion and its record. There is no state in between. They are created by the store's idempotent statements, as `store_path_keys` is, so the schema version does not change. They belong to the store-mode tables that a return to file mode keeps, as the audit rows do, so the next migration finds them in the same file. A backup copies them together with the pages that they speak about. The copy of the Records part of the store leaves them empty, like the other store-mode tables. A store that is rebuilt from that copy alone has therefore lost its keys, and a file that returns after that is adopted. The same holds for a portable export made before the removal, when it is imported. The documentation of both says so.

The commit:

- deletes the canonical rows: the pages, the binary records, the held bodies, and the stored relationships with their history;
- deletes what outlives an ordinary delete by design: the unit anchors, the identity rows and the earlier paths of each page. No new page can hold the path yet, so the path decides;
- writes the marker: the reference, the date, the state `purging`, the list of work and the list of what stays (D7);
- writes the keys that block a return, as digests: of each case-folded path, of each page's bytes, of each page's own reference, of each original that no other page uses, and of the saved address when its Source goes;
- queues the ordinary work for a deleted page, and an audited projection for each page that stays and had a relationship to the Source;
- keeps the Source's sensitivity class under its retired name, without text, because pages that cite it may be protected by it.

The plan and the commit find the set by one read of every page of the vault, because a page in Trash or a copy has no index that leads to it. The question how far a removal is looks at the marker first. It reads the marker and the places on its lists, and not the pages.

The number of statements grows with the pages of the set and not with their units or links, because one statement for each table and page clears the rows. An anchor that a relationship wrote into a page that stays is that page's own text, and it stays. The citing page's stored text does not change. Its projected file loses the relationship line, and the plan lists each such page.

A removal of many pages can hold the store longer than an ordinary write. It is a rare act that the person confirmed, so the bar for governed write holds leaves it out by name.

The cost of planning and confirming a removal in a vault of 100,000 pages is unmeasured, as is the longest wait for a save.

While a governed deletion or recovery is open on one of the paths, the confirmation refuses with that reason and the link stays usable. The recovery's own guard answers that question.

An original's bytes go only when no other binary record in the store holds the same digest. The commit reads that from the store's own table, because the derived media ledger can answer "unknown". The file is deleted later, so the work step reads the table again just before it deletes. It holds the guard that a filing of the same bytes also takes from that read until the file is gone. A person who saves the same file again in between keeps it.

**What stays inside the database files.** After an ordinary delete, a full-text index keeps the deleted page's words in its old segments, in order, so the whole text could be rebuilt from them. Later backups copy them. The removal therefore runs the extension's `optimize` command on each full-text index. It is one statement for each index. It writes the index again without deleted entries, and no save can come in between. Each removal writes every listed index again as a whole while it holds the store or the sidecar file. Saves wait meanwhile.

**When an index is cleaned.** An index is cleaned only after the last write that can still touch a row with the old text. The commit does not delete the store's search rows. The derivation queue does that later, and a failed entry waits for its retry. An `optimize` before that delete keeps the words, because the delete then only marks them.

So step 8 of D4 reads the queue and runs `optimize` in one store transaction. It does nothing while an entry, due or failed, is left for a page that the removal deleted or wrote again. Pages written again are a recording that lost copied text, the activity log and the index page. The item then stays on the work list, also after a restart. While an entry keeps failing, the removal is unfinished.

A sidecar has no such queue. In one transaction of each sidecar file, the step deletes the rows of every page that the removal deleted or wrote again, and then runs `optimize`. It deletes through the file's own writer, because that writer's connection holds the triggers that also clear the terms. It finds rows that are keyed by an anchor or by an original's path too. It marks the file as behind for each page that stays, and the page's own later update adds the new rows. Another process may have read the Source before the commit. So each writer of a sidecar notes the latest removal in the snapshot that it reads pages from. It looks again inside its write transaction. When a removal came in between, it writes nothing and reads again.

| File | Full-text indexes |
|---|---|
| the store | `fts`, `tri`, `title_fts`, `unit_fts`, `name_mention_fts` |
| each embedding sidecar that serves or is being built | `chunk_lexical_terms`, and `chunk_terms` of an earlier release |
| the working-set sidecar | `anchor_terms` |
| the dataset-values sidecar | `value_fields`, `value_compact` |
| `.lexical.sqlite`, which a migration from file mode leaves | all: the file is emptied and stays |

**The three files of file mode.** A migration leaves `.lexical.sqlite`, `.graph.sqlite` and `.refs.sqlite` in place, with the page data of that day. The service still asks whether they exist: page references and the listing by file type fail without the search file. So the removal empties each file and keeps it:

1. In one transaction, delete every row of every table that holds page data. Clear the tables that triggers write last, such as the change journal and the graph's saved rows.
2. In the same transaction, run `optimize` on each full-text index. Without it, `VACUUM` copies the old segments with their words.
3. Run `VACUUM`. An empty table has no rows to renumber.
4. Truncate the write-ahead log and read the result. While a reader holds the log, the item stays on the work list.

The schema, the version marks and the other rows of the three `meta` tables stay. One kind of row goes, because it could prove an empty file current: the `recall_checkpoint:` and `triple:` rows of the search file, and the recall checkpoint of the graph file. Without them, today's readers treat the search file as stale and compare the graph file with the pages themselves. The graph's availability marker stays, because the reply to a save reads it. Without the recall checkpoint, a reader that finds the marker still compares the file with the pages.

**The graph's record of past saves stays.** It is the `graph_sync_*` rows of `.graph.sqlite`, the files `.graph-sync*.json` and the folder `.graph-commit-receipts`. They hold names, digests, result states and the term that a save asked the vocabulary for, and no page text. They are live in store mode: a save that waits reads its receipt as the proof of its commit. Deleting a part of them makes the rest read as damaged.

A rollback fills the three files as it fills missing ones. The search file's check finds no page and adds every page, and the graph and the references are always rebuilt. A maintenance run can fill the search file earlier, from the pages that are left. The next removal empties it again.

**Files that no check asks for.** The removal deletes these whole, with their journal files:

- staged and half-built copies of an index;
- the private folder of a migration that stopped, with the staged store in it;
- an embedding sidecar that no longer serves, and index files under names of earlier releases.

A whole store that was put aside is not one of these. It is a kept copy (D6).

From this release on, every connection that writes the store, a sidecar or a state database also overwrites what it deletes (`secure_delete`), through one shared helper, because the setting holds for one connection only.

Single scraps can still remain in unused bytes of a file: older releases did not overwrite, and SQLite leaves bytes behind when it moves a row. So the service does not claim a clean file. The plan, the confirmation page and the reply of every removal carry one fixed sentence, the fragment notice: scraps of the Source's text can remain inside Evermatter's database files and in later backups, where no read or search reaches them. It is not the state of a place.

This change does no deeper cleaning. Scratch runs showed that the other in-place ways fail in some case: `VACUUM` may renumber rows that search joins on, the `secure-delete` option of FTS5 left an index that failed its integrity check, blank rows do not reach pages in use, and a merge in steps beside other saves can end with the words still there. A cleaning that rewrites the files with the service's writers stopped is a change of its own. It would let the service drop the notice.

### D4. The work after the commit finishes by itself

Each step can repeat, and its result is written to the marker:

1. Delete the projected files and the previews. A file whose bytes are not those of the confirmed set is left alone and reported as a returned file.
2. A staged copy in an open import stays, also after that import ends, until the person deletes it. The reply says so. A copy in a folder that no import made belongs to the person and stays on the list. In a finished import, delete a copy unless another Source keeps its original, then list it with that reason.
3. Delete each original from the pool after the second check of D3. This needs a new removal call there, because today only cache eviction deletes a pool file.
4. Delete each replica version that no other live binding lists, in each store that can delete. Only filings of the same bytes share a stored version, so the digest check of D3 in the store's own table decides this too. The publication guard is held from that read until the version is gone, also when a store comes back later. A read that cannot answer keeps the version. First retire the Source's own replica rows and queued copies, and the damage record of the version that goes. A copy of the original that is still uploading at the commit is deleted when it ends, or listed as remaining. A check then does not take the missing version for damage and does not copy it back. The `filesystem` store gets a removal call for this. A B2 store has a key without a delete right on purpose, so its copy is a kept copy. While a store that can delete is away, the item stays on the work list and the reply says `remaining`.
5. Clear each other place that the registries of D6 name, in the way that its entry says, then check it. These are the three files of file mode and the files that no check asks for (D3), and the state files and databases. A vector, a preview, an encrypted replica object and a packed export hold no readable word, so their check is by key and not by text.

   Two places stay. The service's logs hold times, names, results and the person's own questions, so the reply lists them among the places that keep the name (D7). A file that a killed save or media job left in the system's temporary folder has no name that says whose it is, so it is a kept copy.
6. Close queued, failed and kept saves, upload holds, fetch jobs and comments jobs that carry the Source, and delete their arguments. They are found by reference, by address or by digest, never by words in their text. The record of a link job goes too, because a later job would reuse the page and the bytes that it names. The job's folder is cleared after its child process has ended. The filing step refuses removed files from an import that began before the removal, from any folder and whoever asks, and says that the owner removed them. An import from the staging area began with its first scan, any other import with its own. A later import can file them as a new save.
7. Clear the description of the Source in the activity log and the index pages, and delete its held exports.
8. Clean each sidecar and each full-text index by the rule of D3, then truncate each write-ahead log. Truncation waits for readers, so it has a deadline. When the deadline passes, the item stays on the work list.
9. Look again for a staged copy of an index, because a standby can write one while the work runs, and delete it. Look once more at what stays (D7). Then delete the names and paths from the list of work, which then holds only states, digests and what stays. This is last, because step 8 looks for the paths in the queue.

An item that waits for a replica store which is away does not hold up the other steps. It keeps only the store's name and the version's identifier.

Then the marker's state becomes `removed`. A crash before the commit leaves nothing changed. After it, the next start goes on with the work.

### D5. Nothing brings it back

Content enters a store-mode vault through six doors, and each one asks the same function about the keys, through an index:

- the store commit, for pages and for binary records, also when an outside new or renamed file is imported as a record change;
- the record of a held outside edit, which the projector and the importer write in their own transactions;
- the migration into store mode, also after a rollback;
- the pool's hydration of an original from a replica;
- the fetch of an address;
- the search rows of a file that the store does not hold. The importer's sweep, the registry pass and a migration derive them from the disk.

None of them looks anything up when the vault has no marker. The keys hold for a path in any letter case, as the store's paths do.

- **A file that returns** matches by bytes, or when it has the memory ID of a removed page as its own, at any path. A note that only cites the Source is adopted. A copy that was renamed and edited still matches. The person's new save of the same thing has a new reference, so it goes in. A page that the store already holds is the person's, also when it has the old memory ID, and an edit of it goes in. The importer does not adopt a returned file. The marker records that a file returned, without its path. The service reads the path from the disk when it reports it, and the person chooses to delete it or to keep it as new. A file that is kept gets a new reference. Another file at the same path is an ordinary file.
- **A queued save that was accepted before the removal** is refused at replay, by the time when it was accepted.
- **A fetch or comments job that started before the removal** is refused the same way, in the commit of what it files. The filing carries the address and the start of its job.
- **A new save after the removal** succeeds and retires the keys that it matches. The person may change their mind, also about the same link.

A release from before this change ignores the two tables. After a downgrade all six doors are open, so a file that returns is adopted as today, and unfinished work waits until the newer release runs again. The release notes say so. Raising the store's schema version would prevent it, at the cost of blocking every downgrade.

### D6. The list of places

The reply comes from registries, not from a list in the operation. The store's table registry and the sidecar registry get one more attribute for each table. A third registry covers the files in the state directory. An entry is one of four kinds, a closed set that the registry's schema fixes:

- `clear`: how removal clears the place and how its absence is checked;
- `empty`: the place holds nothing that comes from a Source, with the reason. A vector, a face row and a preview come from a Source. A place with only names, digests and result states is of this kind too. Its entry carries the mark `keeps_name`, such as the change history and the graph's record of past saves (D7);
- `kept`: the place is a kept copy, which removal does not rewrite, with how the owner deletes it. Whole stores that a takeover, a layout change or a rollback put aside are of this kind, and so are the temporary files of D4. The staged store of a migration that stopped is not, and goes (D3);
- `stays`: the place can keep content of the Source by design. The tables of Records are of this kind (D2).

A `kept` and a `stays` place name a kind of entry on the list of D7, and a test fails when the list has no check for that kind.

The folder of the staged imports, `_Imports`, lies in the vault and not in the state directory. The removal looks there by digest, at the plan, at the commit and after the cleaning.

The change is not finished while a place has no entry. A test walks a used vault and fails on a table or a state file that no registry names.

The places include the less obvious ones: face rows, media-job results and speech text, claims, entity evidence, read and query logs, replay receipts, held exports, the folders of link jobs, the three files of file mode and the files that no check asks for (D3). The service cannot see a copy outside these places, such as the folder that a rollback exported to. It finds whole files by their digest, and staged files only in `_Imports`. So it does not find the original in an ordinary folder that an import copied from, or the text inside a larger export file. The documentation says so.

`unknown` therefore has one meaning: a check that should have worked did not.

### D7. One list says what stays

The commit writes the list `stays` on the marker. The plan and the confirmation page show the same list before it. Every reply reads it. An entry leaves the list only when its check finds nothing there, and each check looks at the thing itself. The kinds are a closed set, and each one has a check:

| Kind | The entry is there while |
|---|---|
| `shared` | another Source files the same original, the pool still holds its bytes, or one of its listed replicas remains |
| `staged` | a staged copy stays in an open import, the person's own folder, or a finished import whose original another Source keeps |
| `records` | a Records row that cites the Source is in the store |
| `copy` | a kept copy of D6 lies on this machine |
| `replica` | a copy is in a store that cannot delete it, the owner gave up the store, or the service has yet to confirm its deletion |
| `backups` | always, once a backup was configured or the backup's record shows an earlier one |

So no step decides that something stays without a word. A step that leaves an original alone does so because an entry already names it.

When the last other Source goes, each shared replica without proof of deletion becomes a replica entry. A check that proves its absence clears it for every removal that tracked that version. A question about shared bytes looks up their digest in two indexes over the store's pages. A writer builds them when it opens the store, and every page write maintains them, also in a vault that removes nothing. Task 4.13 measures both.

The other Source can also go without a removal, by an ordinary delete. Then no work deletes its replicas. The entry says so and names the object, so that the person can delete it.

A staged copy that still waits for an import stays on the list until a check finds it gone. A staged copy in the person's own folder says who owns the folder. A finished import's shared copy says that another Source keeps its original. A copy made after the cleaning ended is outside the list.

**A backup never leaves the list by a date.** The keep rules give a day by which they would drop the last backup with the Source, and only if backups run. The reply gives that day and says that nobody checked it. The day counts from the end of the cleaning, because a backup made before that still holds the text. The reply gives no day before that end, while a kept copy of the store lies where backups read, and when the backup's settings are gone. This change does not ask the backup repository.

Each place has one state:

| State | Meaning |
|---|---|
| `removed` | A check found no file, no row and no search result there. |
| `remaining` | Something stays. The reply says that it has no end date, or that the end is not known yet. |
| `unknown` | The service could not check, with the reason. Backups always have this state. |

The first sentence can be repeated as it is, and it always names what is left that the service can find (D6 names the two places that it cannot search). "The Source is removed." appears only when the list `stays` is empty, every step is done and no folder is closed. The fragment notice of D3 follows it in every reply. When every step is done and the list has entries, it says that the Source is removed from Evermatter, and that the named places keep some of it or can still hold a copy. In every other case it says that the Source is gone from reading and search, and which places still hold it or could not be checked. An index that waits for its queue reads `remaining`, and the reply says whether an entry failed.

The name of the Source stays in the pages that cite it and in each place whose entry has the mark `keeps_name`. The reply says that the name stays, and takes the places from the registries.

A caller who is not the owner gets the ordinary not-found answer for the old reference.

**Closed folders.** The release gate promises that a folder which `_access.yaml` excludes is absent from every reply, also to the owner. A removal promises that no copy stays. Both hold, because the two promises have different readers:

- The replies of `sources.remove`, which an agent reads, are those of a vault without the closed folder. They name and count nothing in it, at the plan, while the work runs and at the end. This covers a path, an old name, a count of files that wait, a Records collection and a row or page that cites only pages in closed folders. A Source whose page lies there is not found, and its old name leads to no removal. The marker keeps digests of the folders that each removed file lay in, so the replies can still tell when the file is gone.
- The set never gets smaller. The removal takes each page and file in a closed folder that goes with the Source.
- The confirmation page lists all of the set, closed folders included. Only the owner sees it, after a fresh sign-in, and a person can only confirm what they see. This is the one place that shows it.
- While the access file closes any folder, each reply says that it leaves closed folders out. The first sentence always speaks only for the other folders, including when it names what stays or still needs a check. When nothing stays outside the closed folders and the work has ended, it says "Outside the folders that the access file closes, the Source is removed." The state is then `removed_outside_closed_folders`.

Two other answers were rejected. To leave the copy in the closed folder breaks the promise of the removal, and nobody would learn of it. To refuse the removal tells the agent that the folder holds something.

### D8. Left out of the first version

- File-mode vaults and Cloud cells. One function says whether an install offers removal, and what is missing. The operation, the confirmation page and each feature that depends on removal ask it. It says yes on a personal server in store mode that has its own web address and an owner sign-in.
- An install without an owner sign-in.
- A delete right for B2.
- Removing names from the change history.
- Applying markers again after a backup is restored. The reply says that a restore brings the Source back.
- Removing many Sources at once, and pages that are not Sources.
- Asking the backup repository which backups hold the Source.
- Removing or rewriting Records rows.

### D9. A service erases one capture through the same commit

`sources.erase` keeps its name, arguments, statuses and component names. In a store-mode vault it uses D3's commit and D4's work in place of the file-mode eraser. A second eraser would have to know every place again.

The call adds four things to the removal:

- **Proof of the target.** The custody record, the page's hash and its identity must be the ones that the caller names. A store-mode capture has a custody record like any other. It has no birth of generated copies, because the store makes none; the list of places takes the part of that census.
- **Refusal of dependents.** A person sees what goes and decides (D1). A service does not, so a citing page, a stated relationship, a correction, comments, copied text or a shared original refuses the erasure. The commit asks all of it again.
- **A resumable answer.** The marker is the cutoff. The custody record gets its own cutoff after the commit and its completion after the work, so a stop between them loses nothing.
- **Completion with kept copies.** A service repeats its call until the managed cleanup settles. A backup or another retained copy does not keep it pending. When entries stay, `copies_stay` gives their kinds and counts from D7's checks. They count closed folders too, because the erasure clears those and a count names nothing. The field holds no paths, names or object locators, and works where `sources.remove` is unavailable.

A page that went before the vault moved to the store has no marker. Its erasure answers `unknown`.

## Risks

- **A place nobody listed.** The walk test is the guard. In the proof, a byte scan covers every file that is not a database, and a dump of every table covers the databases.
- **Larger commits.** Each door gets one indexed lookup, only in a vault that has a marker.
- **A replica store that never comes back.** The removal would stay open. The owner can give that replica up, and it then counts as a kept copy with no end date.
- **A repair that replaces the file.** The index repair of file mode builds a new file. A test proves that it never runs on the store's file.
- **A replica store without delete.** The copy stays until the person deletes it there. The reply names it.
