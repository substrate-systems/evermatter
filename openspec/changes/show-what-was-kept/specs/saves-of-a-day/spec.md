## ADDED Requirements

### Requirement: The owner can ask what was saved on a day

`inspect_memory` operation `saves.on_day` SHALL give the owner the saves of one day, by default today in the owner's time zone. It SHALL read the operation log with its archives, the transactions of rows, and the saves that failed, wait or are not confirmed. The reply SHALL lead with one sentence that counts each kind, then list at most 50 items, newest first, each with its time and a name that the person can recognise.

#### Scenario: A day with every kind of save

- **WHEN** a page, a fact and a row were saved on a day and one save failed
- **THEN** the sentence counts three kept and one failed
- **AND** the items name the page, the page of the fact, the row with its collection, and the failed save with its reason

#### Scenario: A page changed later

- **WHEN** a page saved on one day is changed on a later day
- **THEN** both days list it

#### Scenario: A day before the release

- **WHEN** the owner asks for a day whose log entries moved to an archive
- **THEN** the reply lists them

### Requirement: The saves of a day never claim more than their records

The reply SHALL say which record it could not read, and SHALL give no count for it. Upkeep, moves and deletions SHALL NOT count as saves. An entry of a fact SHALL say that the log does not hold its words. With words to look for and no item that holds them, the reply SHALL say that nothing like it reached this memory that day. It SHALL NOT say that something was never saved or that nobody tried.

#### Scenario: The words are not there

- **WHEN** the owner asks for a day with words that no item holds, and a fact was added to a page that day
- **THEN** the reply says that nothing like it reached this memory that day
- **AND** it says to which page a fact was added and that its words are not in the log

#### Scenario: The log cannot be read

- **WHEN** the operation log cannot be read
- **THEN** the sentence says so and gives no number of saved pages

### Requirement: The saves of a day respect access and removal

Only the owner SHALL receive the reply; another caller SHALL get the refusal that the activity section gives. A page or collection that the caller's view does not show SHALL be neither named nor counted. A page that no longer exists SHALL be counted as removed and never named.

#### Scenario: A page in a closed folder

- **WHEN** a page in an excluded folder was saved that day
- **THEN** the reply neither names nor counts it

#### Scenario: A deleted page

- **WHEN** a page saved that day was deleted since
- **THEN** the reply counts one save as removed and does not hold the page's title
