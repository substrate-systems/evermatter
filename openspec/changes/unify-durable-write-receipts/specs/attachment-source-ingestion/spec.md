## ADDED Requirements

### Requirement: A Source batch reply names the files it did not store

A Source batch reply SHALL carry `unapplied` with the count and request positions of each file whose outcome failed. A stored, replayed or unselected file SHALL NOT be named, and `unapplied` SHALL name only files known not to be stored. A reply with no failed file SHALL omit the key. A queued batch whose last attempt may have stored a file SHALL name that file under `unconfirmed` instead.

#### Scenario: A batch with a file that could not be fetched names it

- **WHEN** a Source batch of three files stores the first two and cannot fetch the third
- **THEN** the reply carries `unapplied` with a count of 1 and the third file's request position
- **AND** the receipt of the same batch sent through the intake settles failed with `SAVE_INCOMPLETE`

#### Scenario: A whole batch carries no unapplied key

- **WHEN** a Source batch stores every file
- **THEN** the reply carries no `unapplied` key
