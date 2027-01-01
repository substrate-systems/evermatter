## ADDED Requirements

### Requirement: An edit by a row's key applies when nothing it writes changed since the add
An update that names a store row by its key SHALL apply to the row's current version when an add wrote the row, the row was not retracted since, and nothing that the update writes moved since the version that the add wrote. What moved SHALL be decided as for an update by a stale id.

#### Scenario: The row is as it was added
- **WHEN** a caller adds a row and another caller edits its `count` by the row's key
- **THEN** the edit commits

#### Scenario: Another field changed since the add
- **WHEN** a later change wrote `title`, and a caller edits `count` by the row's key
- **THEN** the edit applies to the current version, and the later `title` stays

### Requirement: Any other use of a row's key for an edit is refused
An update by key that the store cannot prove safe SHALL be refused `ITEM_ID_IS_KEY` with the row's current id and, where the store can tell, the fields that moved. It SHALL write nothing. A busy save SHALL check an update by key as the commit does. A retraction by key SHALL be refused.

#### Scenario: The edited field changed since the add
- **WHEN** a later change wrote `count`, and a caller edits `count` by the row's key
- **THEN** the edit is refused `ITEM_ID_IS_KEY`, names the row's current id and `count`, and the later value stays

#### Scenario: A row that came from files
- **WHEN** a collection moved from files into the store, and a caller edits one of its rows by the row's key
- **THEN** the edit is refused `ITEM_ID_IS_KEY` with the row's current id

#### Scenario: A retraction by key
- **WHEN** a caller retracts a row by its key
- **THEN** the call is refused `ITEM_ID_IS_KEY`, and the row stays

#### Scenario: The store is busy
- **WHEN** the store is busy and a caller edits `count` by the row's key
- **THEN** the save is queued where `count` has not changed since the add, and is refused at the call where it has
