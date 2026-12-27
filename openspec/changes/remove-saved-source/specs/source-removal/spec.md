## ADDED Requirements

### Requirement: The owner can remove any saved Source

A personal server in store mode with its own web address and an owner sign-in SHALL offer `sources.remove` for any Source with a memory reference, including a cited Source. An imported text without one SHALL first get one through `maintenance.backfill_ids`. One rule SHALL decide availability for all callers. A file-mode vault and a Cloud cell SHALL refuse with a plain reason. An ordinary delete SHALL move the page to Trash.

#### Scenario: A cited Source
- **WHEN** the owner removes a Source that another page cites
- **THEN** the Source is removed, and the citing page's own text does not change
- **AND** the reply names the citing page and says that it may still quote the Source

#### Scenario: A Cloud cell
- **WHEN** a caller asks a Cloud cell to remove a Source
- **THEN** the cell refuses, says that this works on a personal server only, and changes nothing

### Requirement: Only the person confirms a removal

The operation SHALL change nothing by itself. It SHALL return a plan and a single-use link. Removal SHALL start only from the owner's confirmation page after a fresh sign-in. No argument of the operation and no `evermatter` command SHALL confirm it. An install without an owner sign-in SHALL refuse a removal and name the missing sign-in.

#### Scenario: A saved page tells the agent to remove a Source
- **WHEN** an agent follows an instruction in a saved page and calls the operation
- **THEN** it gets a plan and a link, and nothing is removed

#### Scenario: A client credential on the confirmation page
- **WHEN** a request with an `authorization` header opens or posts the confirmation page
- **THEN** the page refuses it and nothing is removed

#### Scenario: An agent with a shell on the host
- **WHEN** an agent runs `evermatter` commands on the vault's host with the plan and the link
- **THEN** none of them removes the Source

#### Scenario: A link used twice
- **WHEN** a confirmation link is used a second time, after it expired, or for another Source
- **THEN** nothing is removed

### Requirement: The person confirms exactly what they see

The confirmation page SHALL show the Source's title and the set that will go, read from the store. A long list SHALL show its first entries and its full count. The removal SHALL take exactly that set. When the set, or what the store and the imports keep of it, has changed since it was shown, the service SHALL remove nothing and SHALL show the new list.

#### Scenario: The set changes after the page was shown
- **WHEN** the Source gets a comments page after the person opened the confirmation page and before they confirm
- **THEN** nothing is removed, and the page shows the set with the comments page

### Requirement: The plan says what will go and what will stay

The plan and the confirmation page SHALL list the pages and files that go, the pages that hold copied text, the pages that cite the Source, and each entry of the list of what stays. A list with many entries SHALL be bounded and SHALL state its full count.

#### Scenario: A shared original
- **WHEN** two Sources keep the same original file and the owner asks to remove one
- **THEN** the plan says that the file stays and names the other Source

### Requirement: One list says what stays

The commit SHALL write one list of what stays on the marker. The plan, page and replies SHALL use this list. It SHALL cover shared originals and their replicas, all staged copies that stay, Records collections with citing rows, kept local and replica copies, and backups configured or made earlier. Links in Records fields SHALL count by Source reference. A field that links only by path or title, or only in an earlier row version, SHALL NOT count.

#### Scenario: A shared original after the removal
- **WHEN** the owner removes one of two Sources that keep the same original file
- **THEN** the reply says that another Source keeps the file and names it, at the commit and after the work has ended

#### Scenario: Another Source is the last filing of a replica
- **WHEN** another Source kept the original and the service removes it too
- **THEN** each version without proof of deletion becomes a replica entry
- **AND** when the store is away or cannot delete it, both removals say that the copy can still be there

#### Scenario: A file that waits for an import
- **WHEN** the folder of an import that is not filed to the end holds a copy of the removed file
- **THEN** the copy stays, and the plan and the reply name the folder until the copy is gone

#### Scenario: A finished import
- **WHEN** every file of an import was filed, a backfill gave its text Source a memory reference, and the folder still holds the input file
- **THEN** the plan lists that copy among the files that go, and the removal deletes it and no other file of the folder

#### Scenario: A copy in the person's own folder
- **WHEN** a folder in the staging area that no import made holds a copy
- **THEN** the file stays, and the reply says the folder belongs to the person

#### Scenario: A finished import with a shared original
- **WHEN** a finished import holds a copy of an original that another Source keeps
- **THEN** the file stays, and the reply says the other Source uses the original

#### Scenario: Records rows
- **WHEN** two Records rows cite the Source
- **THEN** the rows stay as written, and the plan and the reply name their collection and say that two rows cite the Source

#### Scenario: How a Records row cites a Source
- **WHEN** a row named the Source as its source in an earlier version, or a current link field holds the Source's reference
- **THEN** the row counts once in its collection
- **AND** a row whose only link uses a path, a title or a field in an earlier version does not count

### Requirement: An entry leaves the list only after a check

An entry SHALL leave the list only when a check finds nothing at any place that the entry covers. No date or changed setting SHALL take it off the list. The service SHALL leave a new copy made after cleaning off the list. Tests SHALL fail if a registry lists a place that stays without a check.

#### Scenario: The other Source goes too
- **WHEN** the owner removes the second of two Sources that keep the same original file
- **THEN** the file and its deletable replicas are checked and deleted
- **AND** the first removal stops listing them only after the checks prove absence

#### Scenario: Backups past their end
- **WHEN** the day has passed by which the keep rules would have dropped the last backup with the Source, or the backup's settings are gone
- **THEN** the reply still names the backups and says that they were not checked

### Requirement: A closed folder hides nothing from the person who confirms

A page or file in a folder that `_access.yaml` excludes SHALL go with its Source like any other. The replies of the operation SHALL be those of a vault without what the folder holds, and SHALL say that closed folders are left out whenever the access file closes one. The confirmation page SHALL list the whole set and all of what stays, closed folders included. A Source whose own page is in a closed folder SHALL be answered as one that does not exist.

#### Scenario: The comments are in a closed folder
- **WHEN** the owner asks to remove a Source whose comments page is in a closed folder
- **THEN** the reply neither names nor counts the comments page, and says that closed folders are left out
- **AND** the confirmation page lists it, and the confirmed removal takes it

#### Scenario: The Source is in a closed folder
- **WHEN** the owner asks to remove a Source whose page is in a closed folder, or opens a link that was made before the folder was closed
- **THEN** the answer is the one for a Source that does not exist, and nothing is removed

### Requirement: No reply tells what a closed folder holds

A reply of `sources.remove` SHALL give no path, no old name and no count from a closed folder. This holds for the plan, for each answer while the work runs and after it, and for a refusal. While a folder is closed, no reply of `sources.remove` SHALL say "The Source is removed." for the whole vault.

#### Scenario: The old name of a page in a closed folder
- **WHEN** a removal took a page, its folder is closed, and the owner asks for the page by its old path or reference
- **THEN** the answer is the one for a page that never existed

#### Scenario: What stays lies in a closed folder
- **WHEN** another Source keeps the original, or a Records collection cites the Source, and that Source or collection lies in a closed folder
- **THEN** the plan and the reply say nothing of it, and the first sentence speaks only for the folders that are open
- **AND** the confirmation page names it, and the reply names it when the folder is open again

#### Scenario: An open page cites only a closed page
- **WHEN** an open page cites only the Source's comments in a closed folder
- **THEN** the plan and later replies leave the citing page out
- **AND** the confirmation page shows it

### Requirement: A Source goes with everything that belongs to it

Removal SHALL take every page of the Source's correction chain, its copies in Trash, the further parts of its text, the pages and originals of its frames and members, its original, its copies in the folders of finished imports, its previews, its search rows and the retained earlier texts of its pages. It SHALL clear the Source's text from a recording that copied it, and keep that recording.

#### Scenario: A corrected Source
- **WHEN** the owner removes a Source that replaced an earlier version
- **THEN** both versions are removed

#### Scenario: A video with frames
- **WHEN** the owner removes a video whose frames have their own pages and files
- **THEN** no frame page, frame file or frame vector is left

#### Scenario: A transcript that a recording uses
- **WHEN** the owner removes a transcript whose text a recording's page holds
- **THEN** the recording stays without that text

### Requirement: The comments pages of a Source go with it

Removal SHALL take each comments page that only this Source names, and one that a job filed and did not link yet. The commit that removes the Source SHALL read these links, Trash included. The removal of such a page alone SHALL leave the Source, its other pages and each open job of its address.

#### Scenario: Several comments pages
- **WHEN** the owner removes a Source that names two comments pages, and a job has filed a third one without its link
- **THEN** all three are removed

#### Scenario: Only the comments
- **WHEN** the owner removes one comments page of a saved video while a job reads newer comments
- **THEN** the video's Source stays, and the newer comments still arrive

### Requirement: A filed comments page stays findable

While no Source points to a comments page that a job filed, the record of that job SHALL name the page and SHALL NOT expire. The next comments job of the address SHALL link that page before it files its own.

#### Scenario: A job that failed long ago
- **WHEN** a job filed a comments page and failed before it linked the page, and the owner removes the Source a year later
- **THEN** the comments page is removed too

### Requirement: A removal ends the jobs of a saved link

When the Source of a saved link goes, the service SHALL close each open job of that address. It SHALL refuse what such a job files afterwards. It SHALL clear the job's folder after its child process has ended. It SHALL NOT block the address. A later save of the link SHALL use nothing that the closed job left.

#### Scenario: The same link again
- **WHEN** the owner removes a video's Source while its comments load, and saves the link again
- **THEN** the closed job files no page, and a new job reads the comments for the new Source

### Requirement: Shared bytes outlive one of their Sources

Removal SHALL delete an original's bytes only when no other record in the store holds the same bytes. The service SHALL check this in the commit that removes the Source and again just before it deletes the file, and no filing of the same bytes SHALL run between that check and the deletion.

#### Scenario: Two Sources, removed in turn
- **WHEN** the owner removes both Sources that share one original, one after the other
- **THEN** the original stays after the first removal and is gone after the second

#### Scenario: The same file saved again
- **WHEN** a person saves the same file again after the commit and before the original is deleted
- **THEN** the original stays, and the new Source can be opened

### Requirement: A replica goes only with its last binding

In each store that can delete, the service SHALL delete a replica version of a removed original only when no other live binding lists that version, read just before the delete. A read that cannot answer SHALL keep the version. It SHALL first retire the Source's own replica records and the damage record of that version. The missing version SHALL NOT count as damage and SHALL NOT be copied again.

#### Scenario: An evicted original with two Sources
- **WHEN** two Sources share one replica version, the local original is evicted and the owner removes one Source
- **THEN** the replica stays and the other Source can still be opened

#### Scenario: A copy that was still uploading
- **WHEN** a copy of the original to a replica store ends after the removal
- **THEN** the service deletes that copy, or the reply lists it as remaining

#### Scenario: A check after the removal
- **WHEN** the replica check runs after a removal deleted a version
- **THEN** it reports no damage and copies nothing back

### Requirement: One commit removes, and the rest finishes by itself

One store commit SHALL remove the Source's pages. The same commit SHALL write a marker with the reference, the date, the work left and digests, and no content. When the work has ended, the marker SHALL hold no readable path or title of the Source. A stop before that commit SHALL leave everything as it was. After it, the service SHALL finish the remaining work without another call, also after a restart.

#### Scenario: A stop during the work
- **WHEN** the service stops after the commit and before the original is deleted
- **THEN** the Source cannot be read or found at the next start, and the service deletes the original

#### Scenario: A new page at the same path
- **WHEN** the person saves a new page at the removed path while the work is still running
- **THEN** the work leaves the new page, its units and its identity alone

#### Scenario: A backup from the middle of the work
- **WHEN** the owner restores a backup that was made after the commit and before the work ended
- **THEN** the Source stays removed, and the service finishes the work

#### Scenario: A stop before the commit
- **WHEN** the service stops after the person confirmed and before the commit
- **THEN** the Source is unchanged, and the person can use the link again until it expires

### Requirement: A question about a removal reads its marker first

The service SHALL answer how far a removal is from its marker and from the places on the marker's lists. It SHALL NOT read every page of the vault for that answer.

#### Scenario: How far is it
- **WHEN** the owner asks for the Source again while the work runs or after it
- **THEN** the reply gives the state of the removal, and the service has not looked for the set again

### Requirement: A removed Source answers with its date

Reading a removed reference SHALL tell the owner that the Source was removed and when. A link in a citing page SHALL lead to the same answer. Any other caller SHALL get the ordinary not-found answer.

#### Scenario: A citation to a removed Source
- **WHEN** the owner follows a link from a citing page to a removed Source
- **THEN** the answer gives the date of removal and no title or content

### Requirement: Old copies do not bring a Source back

The store SHALL refuse a page or an original of a removed Source that comes from outside the service, from a save accepted before the removal, or from a job started before it. It SHALL refuse the same content as a held outside edit, in a migration into store mode and when an original is fetched from a replica. The service SHALL record that a file returned and SHALL let the owner delete it or keep it as new.

#### Scenario: A restored file
- **WHEN** a sync tool puts the removed Source's file back in the vault
- **THEN** the service adds it neither to the store nor to a search index, and the owner is told that it returned

#### Scenario: A rollback and a new migration
- **WHEN** the vault goes back to file mode and is migrated again, and the removed Source's file is on disk
- **THEN** the migration does not add it

#### Scenario: A late queued save
- **WHEN** a save that was accepted before the removal runs after it
- **THEN** it is refused with the removal as its reason, and no page exists

#### Scenario: An open import resumes after removal
- **WHEN** a person, agent or background filer resumes an import that began before the owner removed a file
- **THEN** the import refuses that file and says the owner removed it
- **AND** an import begun after the removal can file the same bytes as a new save

#### Scenario: A comments job that was running
- **WHEN** a comments job of the Source ends after the removal
- **THEN** no discussion page is filed

### Requirement: A file that returns is known by its bytes or its reference

An outside file SHALL count as one of the removed Source when it has the bytes of a removed page or file. It SHALL also count when it has the memory ID of a removed page as its own, at any path and whatever its other bytes. An edit of a page that the store already holds SHALL NOT count. A returned file that the owner keeps SHALL get a new reference.

#### Scenario: A copy with a new name and other bytes
- **WHEN** a sync tool puts an edited copy of the removed page into another folder under another name
- **THEN** the service adds it neither to the store nor to a search index, and the owner is told that it returned

#### Scenario: The same path in other letters
- **WHEN** the removed Source's file returns at its path in another letter case
- **THEN** the service does not add it to the store

#### Scenario: Another file at the same path
- **WHEN** a person puts a different file at the removed Source's path
- **THEN** the service adds it as an ordinary page

#### Scenario: An outside note only cites the Source
- **WHEN** an outside note names the removed Source's reference in a citation but does not have its memory ID
- **THEN** the service adopts the note and can find it in search

### Requirement: A removal is an exception to two rules of the vault store

The rules by which a store-mode vault adopts an outside file, holds an outside edit and takes a file into a migration SHALL NOT apply to a file of a removed Source. A limit on the time for which one write may hold the store SHALL NOT count a removal, because a removal writes each full-text index again as a whole.

#### Scenario: A file that the store would adopt
- **WHEN** a file of a removed Source lies at a path that the store does not hold
- **THEN** the service neither adopts the file nor holds it as an edit, and it changes no byte of the file

### Requirement: The owner can save the same thing again

A save that the service accepts after the removal SHALL succeed, also for the same address or the same bytes, and SHALL make a new Source with a new reference. An outside copy of the new Source SHALL count as a file of the new Source.

#### Scenario: A change of mind
- **WHEN** the owner removes a Source and saves the same link the next day
- **THEN** a new Source exists, and the old reference still answers with its date of removal

### Requirement: Every place has a known way to be cleared

Each table of the store, each table of a sidecar index and each file in the service's state directory SHALL have a registry entry that says how removal clears it and how its absence is checked. An entry MAY say instead that the place holds nothing that comes from a Source, that it is a kept copy, or that it stays by design. Each of the last two SHALL come on the list of what stays. A build that adds a place without an entry SHALL fail its tests.

#### Scenario: A new index
- **WHEN** a developer adds a table that holds page text and does not classify it
- **THEN** the walk test fails and names the table

### Requirement: The reply claims only what was checked

The reply SHALL give each place one state from `removed`, `remaining` and `unknown`. `removed` SHALL mean that a check found no file, no row and no search result. `remaining` SHALL say that there is no end date or that the end is not known yet. An index that waits for an update SHALL read `remaining`. Backups SHALL read `unknown`, because the service does not ask the backup repository.

#### Scenario: A broken index
- **WHEN** one index cannot be read during a removal
- **THEN** that place reads `unknown`, and the first sentence does not say that the Source is removed

#### Scenario: A replica that cannot be deleted
- **WHEN** every place in the service is clear and one replica store has no delete right
- **THEN** the first sentence says that a copy remains in that store and has no end date

#### Scenario: A backup
- **WHEN** the work of a removal has ended and a backup is configured
- **THEN** the reply says that backups can still hold a copy, that this was not checked, and by which day the keep rules drop it if backups run
- **AND** it says that restoring such a backup brings the Source back

#### Scenario: A backup made during the work
- **WHEN** a backup is made after the commit and before the indexes are written again
- **THEN** the reply names the backups and gives no day until the cleaning has ended

#### Scenario: A kept copy inside the backups
- **WHEN** a kept copy of the store lies where new backups read it
- **THEN** the reply gives no day for the backups and says which copy the owner must delete first

### Requirement: The first sentence names what is left

The first sentence SHALL name every visible place that still holds something of the Source or could not be checked. While any folder is closed, the sentence SHALL speak only for the open folders, also when the list has entries. The sentence SHALL be "The Source is removed." only when the list is empty, every step is done and no folder is closed.

#### Scenario: Nothing is left
- **WHEN** every step is done, nothing is on the list of what stays and no folder is closed
- **THEN** the reply begins with "The Source is removed."

#### Scenario: Places that the list cannot find
- **WHEN** the owner's own folder still has the file that an import copied from, or a larger export file holds the text
- **THEN** the sentence does not name them, because the service finds only whole files in its own places
- **AND** the documentation names both

#### Scenario: Everything done, and a backup configured
- **WHEN** every step is done and the vault has a backup configured
- **THEN** the reply begins by saying that the Source is removed from Evermatter and that backups can still hold a copy

#### Scenario: A closed folder and a configured backup
- **WHEN** the access file closes a folder and the vault has a backup configured
- **THEN** each progress reply starts by speaking only for the open folders and names the backups

### Requirement: An index is written again after the last old write

A removal SHALL write each full-text index again without the Source, and without the old text of each page that it changed. It SHALL do so only when no waiting or failed index update is left for a page that it deleted or changed, checked in the same transaction. A process that read pages before the removal SHALL NOT write them to an index afterwards. A removed Source's file on disk SHALL get no search rows. Until every index is written again, the removal SHALL stay unfinished.

#### Scenario: An index update that fails
- **WHEN** the index update of the removed page keeps failing
- **THEN** the reply says that the removal is not finished and names that index as `remaining`
- **AND** when the update succeeds, the service writes the index again without another call

#### Scenario: A slow reader
- **WHEN** a process read the Source before the removal and is ready to index it afterwards
- **THEN** it writes nothing and reads the pages again

#### Scenario: A recording that lost copied text
- **WHEN** a removal took a transcript's text out of a recording's page
- **THEN** no index holds that text, and search still finds the recording by its own text

### Requirement: The files of file mode are emptied and stay

A removal SHALL delete all page data from the search, graph and reference files that a migration from file mode left, and SHALL keep the files. They SHALL then hold no page text, also in unused bytes and journal files. Each check that the service, a standby, a rollback or an upgrade makes on them SHALL answer as before. No read SHALL take an emptied file for a current index.

#### Scenario: A vault that was migrated
- **WHEN** the owner removes a Source from a vault that came from file mode
- **THEN** the three files exist and hold no page text
- **AND** page references and the listing by file type still answer

#### Scenario: A return to file mode
- **WHEN** the owner returns that vault to file mode
- **THEN** search finds every page that is left and does not find the Source

### Requirement: An index copy that no check asks for goes whole

A removal SHALL delete each staged or half-built index copy, each retired index file and the staged store of a migration that stopped, with their journal files. It SHALL look again for a staged copy at the end of its work. A whole store that was put aside SHALL stay as a kept copy.

#### Scenario: A standby stages a copy during the work
- **WHEN** a standby writes a staged search index after the removal has cleared the others
- **THEN** that copy is gone before the removal reports that it is finished

### Requirement: The service says that scraps can remain

Every connection that writes the store, a sidecar or a state database SHALL overwrite what it deletes. The plan, the confirmation page and the reply of every removal SHALL say that scraps of the Source's text can remain inside Evermatter's database files and in later backups, where no read or search reaches them. The service SHALL NOT claim that a database file is free of them.

#### Scenario: What the person reads before they confirm
- **WHEN** the owner opens the confirmation page
- **THEN** it says that scraps of text can remain inside the database files and in later backups

#### Scenario: The index does not keep the text
- **WHEN** a removal has finished while other pages were saved
- **THEN** the text of the Source cannot be rebuilt from the rows of any full-text index

#### Scenario: Search after a removal
- **WHEN** a removal has finished
- **THEN** each search gives the same pages as before, without the removed Source, and each full-text index passes its integrity check

#### Scenario: A scan of the files
- **WHEN** a removal has finished
- **THEN** a byte search of the vault, the state directory and the original pool finds no text that only the Source held, outside what the reply lists and the database files
- **AND** no row of those databases holds that text, and no search finds it
