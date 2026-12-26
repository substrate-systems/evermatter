## ADDED Requirements

### Requirement: The owner can remove any saved Source

A personal server in store mode SHALL offer `sources.remove` for any Source, whatever saved it and whether or not another page cites it. A vault in file mode and a Cloud cell SHALL refuse it with a plain reason and change nothing. One rule SHALL decide whether an install offers removal, and each feature that depends on removal SHALL ask it. An ordinary delete SHALL keep moving a page to Trash.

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

The confirmation page SHALL show the Source's title and the set that will go, read from the store. A long list SHALL show its first entries and its full count. The removal SHALL take exactly that set. When the set has changed since it was shown, the service SHALL remove nothing and SHALL show the new set.

#### Scenario: The set changes after the page was shown
- **WHEN** the Source gets a comments page after the person opened the confirmation page and before they confirm
- **THEN** nothing is removed, and the page shows the set with the comments page

### Requirement: The plan says what will go and what will stay

The plan SHALL list the pages and files that go, the files that stay because another page uses them, the pages that hold copied text, the pages that cite the Source, and each backup that holds it with its end date. A list with many entries SHALL be bounded and SHALL state its full count.

#### Scenario: A shared original
- **WHEN** two Sources keep the same original file and the owner asks to remove one
- **THEN** the plan says that the file stays and names the other Source

### Requirement: A closed folder hides nothing from the person who confirms

A page or file in a folder that `_access.yaml` excludes SHALL go with its Source like any other. The replies of the operation SHALL be those of a vault without what the folder holds, and SHALL say that closed folders are left out whenever the access file closes one. The confirmation page SHALL list the whole set, closed folders included. A Source whose own page is in a closed folder SHALL be answered as one that does not exist.

#### Scenario: The comments are in a closed folder
- **WHEN** the owner asks to remove a Source whose comments page is in a closed folder
- **THEN** the reply neither names nor counts the comments page, and says that closed folders are left out
- **AND** the confirmation page lists it, and the confirmed removal takes it

#### Scenario: The Source is in a closed folder
- **WHEN** the owner asks to remove a Source whose page is in a closed folder, or opens a link that was made before the folder was closed
- **THEN** the answer is the one for a Source that does not exist, and nothing is removed

### Requirement: A Source goes with everything that belongs to it

Removal SHALL take every page of the Source's correction chain, its copies in Trash, the further parts of its text, the pages and originals of its frames and members, its original, its previews, its search rows and the retained earlier texts of its pages. It SHALL clear the Source's text from a recording that copied it, and keep that recording.

#### Scenario: A corrected Source
- **WHEN** the owner removes a Source that replaced an earlier version
- **THEN** both versions are removed

#### Scenario: A video with frames
- **WHEN** the owner removes a video whose frames have their own pages and files
- **THEN** no frame page, frame file or frame vector is left

#### Scenario: A transcript that a recording uses
- **WHEN** the owner removes a transcript whose text a recording's page holds
- **THEN** the recording stays without that text

### Requirement: The pages kept with a Source go with it

Removal SHALL take each page that names the Source as the one it is kept with, such as a recording. It SHALL take each comments page that only this Source names, and one that a job filed and did not link yet. The commit that removes the Source SHALL read these links, Trash included. The removal of such a page alone SHALL leave the Source, its other pages and each open job of its address.

#### Scenario: Several comments pages
- **WHEN** the owner removes a Source that names two comments pages, and a job has filed a third one without its link
- **THEN** all three are removed

#### Scenario: Only the recording
- **WHEN** the owner removes the recording of a saved video while its comments load
- **THEN** the video's Source stays, and its comments still arrive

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

One store commit SHALL remove the Source's pages. The same commit SHALL write a marker with the reference, the date, the work left and digests, and no content. When the work has ended, the marker SHALL hold no readable path or title. A stop before that commit SHALL leave everything as it was. After it, the service SHALL finish the remaining work without another call, also after a restart.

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

### Requirement: A removed Source answers with its date

Reading a removed reference SHALL tell the owner that the Source was removed and when. A link in a citing page SHALL lead to the same answer. Any other caller SHALL get the ordinary not-found answer.

#### Scenario: A citation to a removed Source
- **WHEN** the owner follows a link from a citing page to a removed Source
- **THEN** the answer gives the date of removal and no title or content

### Requirement: Old copies do not bring a Source back

The store SHALL refuse a page or an original of a removed Source that comes from outside the service, from a save accepted before the removal, or from a job started before it. It SHALL refuse the same content as a held outside edit, in a migration into store mode and when an original is fetched from a replica. This holds in place of the store's rule that it adopts a file that returns. The service SHALL record that a file returned and SHALL let the owner delete it or keep it as new.

#### Scenario: A restored file
- **WHEN** a sync tool puts the removed Source's file back in the vault
- **THEN** the service adds it neither to the store nor to a search index, and the owner is told that it returned

#### Scenario: A rollback and a new migration
- **WHEN** the vault goes back to file mode and is migrated again, and the removed Source's file is on disk
- **THEN** the migration does not add it

#### Scenario: A late queued save
- **WHEN** a save that was accepted before the removal runs after it
- **THEN** it is refused with the removal as its reason, and no page exists

#### Scenario: A comments job that was running
- **WHEN** a comments job of the Source ends after the removal
- **THEN** no discussion page is filed

#### Scenario: The same path in other letters
- **WHEN** the removed Source's file returns at its path in another letter case
- **THEN** the service does not add it to the store

#### Scenario: Another file at the same path
- **WHEN** a person puts a different file at the removed Source's path
- **THEN** the service adds it as an ordinary page

### Requirement: The owner can save the same thing again

A save that the service accepts after the removal SHALL succeed, also for the same address or the same bytes, and SHALL make a new Source with a new reference.

#### Scenario: A change of mind
- **WHEN** the owner removes a Source and saves the same link the next day
- **THEN** a new Source exists, and the old reference still answers with its date of removal

### Requirement: Every place has a known way to be cleared

Each table of the store, each table of a sidecar index and each file in the service's state directory SHALL have a registry entry that says how removal clears it and how its absence is checked. An entry MAY say instead that the place holds nothing that comes from a Source, or that it is a kept copy. A build that adds a place without an entry SHALL fail its tests.

#### Scenario: A new index
- **WHEN** a developer adds a table that holds page text and does not classify it
- **THEN** the walk test fails and names the table

### Requirement: The reply claims only what was checked

The reply SHALL give each place one state from `removed`, `remaining` and `unknown`. `removed` SHALL mean that a check found no file, no row and no search result. `remaining` SHALL give the end date, or say that there is none or that it is unknown. An index that waits for an update SHALL read `remaining`. The first sentence SHALL name every place that still holds a copy or could not be checked. It SHALL say that the Source is removed without naming a place only when none is left.

#### Scenario: A broken index
- **WHEN** one index cannot be read during a removal
- **THEN** that place reads `unknown`, and the first sentence does not say that the Source is removed

#### Scenario: A replica that cannot be deleted
- **WHEN** every place in the service is clear and one replica store has no delete right
- **THEN** the first sentence says that a copy remains in that store and has no end date

#### Scenario: A backup
- **WHEN** a backup made before the removal still exists
- **THEN** the reply names it with its end date and says that restoring it brings the Source back

#### Scenario: A backup made during the work
- **WHEN** a backup is made after the commit and before the indexes are written again
- **THEN** the reply names it as a copy that still holds the text, with its end date unknown until the cleaning ends

#### Scenario: A kept copy inside the backups
- **WHEN** a kept copy of the store lies where new backups read it
- **THEN** the reply gives no end date for the backups and says which copy the owner must delete first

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
- **THEN** a byte search of the vault, the state directory and the original pool finds no text that only the Source held, outside the kept copies that the reply lists and the database files
- **AND** no row of those databases holds that text, and no search finds it
