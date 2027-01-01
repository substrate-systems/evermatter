## ADDED Requirements

### Requirement: The owner can ask what was kept in a range of days

`inspect_memory` operation `saves.on_day` SHALL give what was kept and changed from one date to another, at most 31 days, in the owner's time zone, by default today. It SHALL read the operation log with its archives, and the transactions of rows. The reply SHALL lead with one sentence that counts notes, facts, files, rows and changed pages, each thing once, and the calling app's saves that failed, wait or are not confirmed. It SHALL then list at most 50 kept or changed items, newest first.

#### Scenario: A day with every kind of save

- **WHEN** a note, a fact, a file and a row were kept on a day and one save failed
- **THEN** the sentence counts each of them once
- **AND** the items name the note, the fact by its present words and its page, the file, and the row with its collection
- **AND** the failed save stands in the count, and the next call names the queued-write review

#### Scenario: A kept file and its page

- **WHEN** a file was kept, which writes the file and a page that describes it, and the page was edited later that day
- **THEN** the reply counts one file and shows it under the title of the page
- **AND** it does not call the page uncertain

#### Scenario: A failed save that was sent again

- **WHEN** a save failed and the same call landed later, or a save landed and only its follow-up failed
- **THEN** the reply does not count it as failed

#### Scenario: A later save on the same page

- **WHEN** the intake marked a failed or refused save as followed by a later save to the same target
- **THEN** the reply counts it apart from the failed ones, says that a later save changed the same place, and does not say whether its content was kept

#### Scenario: A failure without a mark

- **WHEN** a queued fact failed and a different fact later landed on its page
- **THEN** the reply counts it as failed

#### Scenario: A page changed five times

- **WHEN** one page is edited five times on a day
- **THEN** the sentence counts one changed page

#### Scenario: A day in an archive

- **WHEN** the entries of the asked day moved to an archive of the log
- **THEN** the reply lists them

#### Scenario: A row of a collection kept in files

- **WHEN** a row was logged with a date and no time
- **THEN** its item says that the time was not recorded

#### Scenario: Many things at once

- **WHEN** one or more imports keep readable files, or a call adds more than ten readable rows to one collection
- **THEN** one item stands for them with their count
- **AND** the import summary takes its time from the newest entry that contributes a readable page

#### Scenario: An autumn clock change

- **WHEN** the local clock repeats an hour
- **THEN** newer instants appear first

#### Scenario: More than one reply

- **WHEN** more than 50 items are admitted for the dates
- **THEN** the reply bounds each title and offers a continuation for the next items
- **AND** a changed snapshot requires a fresh list

#### Scenario: A memory with many older Sources

- **WHEN** the asked days name none of the Sources that were saved on other days
- **THEN** the reply reads, looks up and decides none of them
- **AND** it builds the names and the words of facts only for the items that it lists

#### Scenario: An entry with an earlier time than the entries before it

- **WHEN** a draft was validated, other pages were then saved, deleted or moved, and the draft was committed last
- **THEN** the reply reads the log in the order in which it was written
- **AND** the deleted page counts as removed and the moved page shows its present title

#### Scenario: A day at the edge of the calendar

- **WHEN** a call asks for a day in the first or the last year that a date can hold
- **THEN** the call is refused with `INVALID_DAYS` and the years that can be asked

#### Scenario: A new person

- **WHEN** a page of a person is created
- **THEN** the reply counts it as kept, not as changed

### Requirement: The saves of a day never claim more than their records

The reply SHALL name unavailable history and withhold its count. A fixed `not_covered` sentence SHALL name what can be missing. "Removed" SHALL require a log entry or row transaction that records the removal. The reply SHALL NOT claim the list is complete or that something never reached memory.

#### Scenario: A fact added and removed

- **WHEN** a fact was added and removed on the same day
- **THEN** the reply counts it as removed since and shows none of its words

#### Scenario: A fact that moved to another page

- **WHEN** a fact was moved to another page after the day on which it was saved
- **THEN** its item says that it is no longer found under the first page, and not that it was removed

#### Scenario: Nothing recorded

- **WHEN** no record holds a save of that day
- **THEN** the sentence reads "No saves are recorded for that day."

#### Scenario: The log cannot be read

- **WHEN** a file of the log or the snapshot that holds it cannot be read
- **THEN** the sentence says so and gives no number of pages and facts

#### Scenario: A move whose places cannot be read

- **WHEN** an entry of a move was edited by hand and its two places can no longer be read
- **THEN** the reply lists the other saves and says that the list can lack items

#### Scenario: A row has no removal record

- **WHEN** a row in the history cannot be found in its readable collection and has no removal record
- **THEN** its item says that the row is not found now

#### Scenario: A collection in files is gone

- **WHEN** one collection in files is gone or cannot be read, and others can be read
- **THEN** the reply counts the rows of the others
- **AND** it says, without a name, that one collection is not counted, if the caller may open the place where that one stood

#### Scenario: Coverage and zone

- **WHEN** the operation lists saved things
- **THEN** it says that it covers only what the caller may open
- **AND** it names saves without readable log entries, raw-protected evidence, older imports without paths, a replaced Source whose present version is not certain, a page that is gone or a kept file without labels if a rule for the caller could apply to it, waiting uploads, and waiting or failed saves from other sign-ins
- **AND** it says if it uses UTC because no zone is set

### Requirement: Each logged operation counts as kept, changed or neither

One table beside the reader SHALL say whether an operation of the log counts as kept, as changed or as neither. An operation outside the table SHALL be counted as another change. An entry with a bare date SHALL count for that date. Removals, moves and upkeep SHALL NOT count as saves. An item SHALL show the present title of a page that moved and the present words of a fact that was reworded.

#### Scenario: An import on a machine whose day is not the owner's

- **WHEN** an import copies files while the date in the owner's time zone differs from the date of the machine
- **THEN** its log entry carries the owner's date and the reply for the owner's today lists the import

#### Scenario: Two revisions of a Source in the same second

- **WHEN** a Source is revised twice in the same second and the second write is repeated
- **THEN** the log holds one entry for each revision and none for the repeated write

#### Scenario: An operation that the table does not name

- **WHEN** the log holds an entry with an unknown operation
- **THEN** the reply counts one other change and does not list it as a save

#### Scenario: An operation of the store that the table does not name

- **WHEN** the store holds a transaction with an unknown operation
- **THEN** the reply counts it as one other change only if the caller may open each row that it touched

#### Scenario: A title that looks like a log entry

- **WHEN** the title of a saved Source holds a line break and a line in the form of a log entry
- **THEN** the reply lists the Source and no page for that line

#### Scenario: A fact changed later

- **WHEN** a saved fact was reworded on a later day
- **THEN** its item shows the present words

#### Scenario: A page that moved

- **WHEN** a page was moved after the day on which it was saved
- **THEN** the item shows the page under its present title

#### Scenario: A page that a change of layout moved

- **WHEN** the vault changed its layout after the day on which a page was saved
- **THEN** the item shows the page under its present title

#### Scenario: A duplicate merge

- **WHEN** a duplicate merges into its retained page or the merge is undone
- **THEN** the operation records a change on the retained page

#### Scenario: Two pages share an old heading

- **WHEN** both pages that match an old heading are readable
- **THEN** the item shows the logged words and says the page is uncertain
- **AND** new headings identify which vault-relative path was written

### Requirement: The saves of a day respect access and removal

Only an unrestricted owner login SHALL receive the list. A refusal SHALL name the queued-write review. Each page, row and import destination SHALL get the decision that a read of it by this caller gets. What that read refuses SHALL give no name, time, count or remark. The reply SHALL withhold names of missing pages and rows and the titles and reasons of failed saves.

#### Scenario: A fact's history

- **WHEN** a fact is saved, changed or removed
- **THEN** the log entry holds the head of its short id and none of its words

#### Scenario: A row or imported page is withheld

- **WHEN** a row or imported page is withheld and others are readable
- **THEN** neither the list nor a summary includes the withheld row or page in its name, count or time

#### Scenario: A page in a closed folder

- **WHEN** a page in an excluded folder was saved that day
- **THEN** the reply neither names nor counts it, for the owner too

#### Scenario: A rule that names the owner

- **WHEN** a rule of the memory withholds a page from the owner, and that page was saved, merged, moved, deleted, imported or replaced
- **THEN** the reply holds no name, time or count of the page and of its facts

#### Scenario: A damaged policy

- **WHEN** the rules of the memory cannot be read, so that every read is refused
- **THEN** the reply lists and counts nothing

#### Scenario: An unknown operation on a page that is closed since

- **WHEN** the page of an operation that the table does not name moved into a closed folder
- **THEN** the reply does not count that operation

#### Scenario: A deleted page

- **WHEN** a page saved that day was deleted since
- **THEN** the reply counts it as removed and does not hold its title

#### Scenario: A replaced Source

- **WHEN** a Source saved that day was replaced since by one that leaves something out
- **THEN** the reply counts one thing, under the title of the Source that replaced it

#### Scenario: A replaced Source without a certain successor

- **WHEN** a Source saved that day was replaced, and the Source that replaced it is gone
- **THEN** the reply neither names nor counts the save
- **AND** it says that it can miss a replaced Source whose present version is not certain

#### Scenario: A restricted login

- **WHEN** a login with limited access asks for a day
- **THEN** it is refused, and the refusal names the review of its own saves

### Requirement: A kept file and a page that is gone are decided whole

A kept file and the page that describes it SHALL be one save, and SHALL be withheld when a closed folder or a rule withholds either from this caller. A page whose bytes are gone, or a kept file without labels, SHALL be withheld when a rule that names this caller could apply to it. A rule that names only somebody else SHALL NOT change the owner's list. For a caller with limits, that decision SHALL stay closed.

#### Scenario: A rule about somebody else

- **WHEN** the only rule of the memory names another audience and needs the content of a page to decide it
- **THEN** the owner's list is the one without that rule, with its removed pages, the pages that can no longer be found and the kept files

#### Scenario: A page that is gone under a rule about the owner

- **WHEN** a rule that names the owner needs the content of a page, and the page is gone
- **THEN** the reply neither names nor counts the page

#### Scenario: One half of a kept file is withheld

- **WHEN** a rule or a closed folder withholds a kept file or the page that describes it
- **THEN** the reply neither names nor counts the save
