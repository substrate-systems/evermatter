## ADDED Requirements

### Requirement: The owner can ask what was kept in a range of days

`inspect_memory` operation `saves.on_day` SHALL give what was kept and changed from one date to another, at most 31 days, in the owner's time zone, by default today. It SHALL read the operation log with its archives, the transactions of rows, and the saves that the queued-write review lists. The reply SHALL lead with one sentence that counts notes, facts, files, rows, changed pages and failed or waiting saves, each thing once, then list at most 50 items, newest first.

#### Scenario: A day with every kind of save

- **WHEN** a note, a fact, a file and a row were kept on a day and one save failed
- **THEN** the sentence counts each of them once
- **AND** the items name the note, the fact by its present words and its page, the file, the row with its collection, and the failed save with its reason

#### Scenario: A page changed five times

- **WHEN** one page is edited five times on a day
- **THEN** the sentence counts one changed page

#### Scenario: A day in an archive

- **WHEN** the entries of the asked day moved to an archive of the log
- **THEN** the reply lists them

#### Scenario: A row of a collection kept in files

- **WHEN** a row was logged with a date and no time
- **THEN** its item says that the time was not recorded

#### Scenario: Many rows at once

- **WHEN** an import adds 500 rows to one collection
- **THEN** one item stands for them with their count

### Requirement: The saves of a day never claim more than their records

An operation of the log SHALL count as kept, changed or neither by one table; an operation outside the table SHALL be counted as another change. Removals, moves and upkeep SHALL NOT count as saves. The reply SHALL name a record that it could not read and give no count for it. It SHALL say when a login exists that leaves no entry in the log, and when the days are in UTC because no time zone is set. It SHALL NOT say that something was never saved or did not reach the memory.

#### Scenario: A fact added and removed

- **WHEN** a fact was added and removed on the same day
- **THEN** the reply counts it as removed since and shows none of its words

#### Scenario: A page that moved

- **WHEN** a page was moved after the day on which it was saved
- **THEN** the item shows the page under its present title

#### Scenario: Nothing recorded

- **WHEN** no record holds a save of that day
- **THEN** the sentence reads "No saves are recorded for that day."

#### Scenario: The log cannot be read

- **WHEN** a file of the log cannot be read
- **THEN** the sentence says so and gives no number of pages and facts

### Requirement: The saves of a day respect access and removal

Only an unrestricted owner login SHALL receive the reply; every other login SHALL be refused, and the refusal SHALL name the queued-write review. A page or collection in an excluded folder SHALL be neither named nor counted, also as the page of a failed save. A page, fact or row that is gone SHALL be counted as removed and never named. The log SHALL hold the short id of a saved fact and none of its words.

#### Scenario: A page in a closed folder

- **WHEN** a page in an excluded folder was saved that day, and another save to that folder failed
- **THEN** the reply neither names nor counts either of them

#### Scenario: A deleted page

- **WHEN** a page saved that day was deleted since
- **THEN** the reply counts it as removed and does not hold its title

#### Scenario: A restricted login

- **WHEN** a login with limited access asks for a day
- **THEN** it is refused, and the refusal names the review of its own saves
