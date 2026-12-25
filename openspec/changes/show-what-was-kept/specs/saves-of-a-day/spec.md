## ADDED Requirements

### Requirement: The owner can ask what was kept in a range of days

`inspect_memory` operation `saves.on_day` SHALL give what was kept and changed from one date to another, at most 31 days, in the owner's time zone, by default today. It SHALL read the operation log with its archives, and the transactions of rows. The reply SHALL lead with one sentence that counts notes, facts, files, rows and changed pages, each thing once, and the calling app's saves that failed, wait or are not confirmed. It SHALL then list at most 50 kept or changed items, newest first.

#### Scenario: A day with every kind of save

- **WHEN** a note, a fact, a file and a row were kept on a day and one save failed
- **THEN** the sentence counts each of them once
- **AND** the items name the note, the fact by its present words and its page, the file, and the row with its collection
- **AND** the failed save stands in the count, and the next call names the queued-write review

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

- **WHEN** an import brings 200 files, or a call adds 500 rows to one collection
- **THEN** one item stands for them with their count
- **AND** the item of an import says that its number counts the files as they were filed, also those closed or deleted since

#### Scenario: A new person

- **WHEN** a page of a person is created
- **THEN** the reply counts it as kept, not as changed

### Requirement: The saves of a day never claim more than their records

The reply SHALL name a record that it could not read and give no count for it. It SHALL say that saves of other apps are not counted as failed, that files under raw protection are not listed, that some logins leave no entry when such a login exists, and when the days are in UTC because no time zone is set. "Removed" SHALL be said only of what the log or the row transactions show removed. The reply SHALL NOT say that something was never saved or did not reach the memory.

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

- **WHEN** a file of the log cannot be read
- **THEN** the sentence says so and gives no number of pages and facts

### Requirement: Each logged operation counts as kept, changed or neither

One table beside the reader SHALL say whether an operation of the log counts as kept, as changed or as neither. An operation outside the table SHALL be counted as another change. An entry with a bare date SHALL count for that date. Removals, moves and upkeep SHALL NOT count as saves. An item SHALL show the present title of a page that moved and the present words of a fact that was reworded.

#### Scenario: An operation that the table does not name

- **WHEN** the log holds an entry with an unknown operation
- **THEN** the reply counts one other change and does not list it as a save

#### Scenario: A title that looks like a log entry

- **WHEN** the title of a saved Source holds a line break and a line in the form of a log entry
- **THEN** the reply lists the Source and no page for that line

#### Scenario: A fact changed later

- **WHEN** a saved fact was reworded on a later day
- **THEN** its item shows the present words

#### Scenario: A page that moved

- **WHEN** a page was moved after the day on which it was saved
- **THEN** the item shows the page under its present title

### Requirement: The saves of a day respect access and removal

Only an unrestricted owner login SHALL receive the reply; every other login SHALL be refused, and the refusal SHALL name the queued-write review. A page or collection in an excluded folder SHALL be neither named nor counted, except in the number of an import. A page or row that is gone SHALL never be named. A failed save SHALL be counted without its title or reason. The log SHALL hold the head of a fact's short id for its save, change and removal, and none of its words.

#### Scenario: A page in a closed folder

- **WHEN** a page in an excluded folder was saved that day
- **THEN** the reply neither names nor counts it, for the owner too

#### Scenario: A deleted page

- **WHEN** a page saved that day was deleted since
- **THEN** the reply counts it as removed and does not hold its title

#### Scenario: A replaced Source

- **WHEN** a Source saved that day was replaced since by one that leaves something out
- **THEN** the reply counts one thing, under the title of the Source that replaced it

#### Scenario: A restricted login

- **WHEN** a login with limited access asks for a day
- **THEN** it is refused, and the refusal names the review of its own saves
