# Spec Delta

## ADDED Requirements

### Requirement: A Rotation Leaves Room For The Next Calls

A rotation SHALL leave the live file at about half of the configured rotation size or less, or with the newest row alone when that row is larger, so that the next calls append without rotating. The retained rows SHALL be no more than the configured count.

#### Scenario: The retained count alone is over the size

- **WHEN** the configured number of newest rows is larger than the rotation size
- **THEN** the rotation keeps fewer rows
- **AND** the calls that follow append without rotating

### Requirement: A Rotation That Stops Partway Loses No Row

An archive SHALL appear under its name only when it is complete and synced to disk. The live file SHALL drop rows only after an archive holds all of them. A rotation SHALL write again an archive that does not hold exactly the rows its name stands for.

#### Scenario: The disk fills during a rotation

- **WHEN** a write stops partway through an archive and the service rotates again
- **THEN** every row is in the archive or in the live file

#### Scenario: An incomplete archive is already there

- **WHEN** a file under the archive's name holds only part of the rows
- **THEN** the rotation writes the whole archive before the live file drops them

### Requirement: A Recall Over REST Leaves A Row

The system SHALL append one row for each recall over REST that passed the check of its key, with the same fields as the row of an MCP call and `rest` as its `transport`. A recall that the retrieve hook made SHALL carry `hook_fetch`: which of the hook's fetches it was, a random id, and how the hook's earlier fetches ended. The row SHALL hold no text of the turn, and the reply SHALL NOT wait for it.

#### Scenario: A chat starts

- **WHEN** the hook recalls over REST at the start of a chat
- **THEN** a row gives the command, the time in the service, what served the call, the release, and that it was the fetch at the start of a chat

#### Scenario: The hook does not name its fetch

- **WHEN** a hook of an older release recalls over REST
- **THEN** its row says that the fetch is unknown

#### Scenario: A header in another form

- **WHEN** the header that names the fetch holds free text
- **THEN** the row keeps none of it

#### Scenario: A wrong key

- **WHEN** a recall over REST comes without a valid key
- **THEN** it leaves no row

### Requirement: A Row Names What Served The Call

Each row SHALL carry `implementation`, which is `python`, `core`, or `fallback` when the core refused and Python served, and `release`, the running release. A row of a call within ten minutes of the process's start SHALL carry `startup`, a deep search `deep`, and a call of the service's own probe client `probe`.

#### Scenario: A row written by Python

- **WHEN** Python serves a call that no core was asked for
- **THEN** its row's `implementation` is `python`, and it names the release

#### Scenario: The core refused

- **WHEN** the core refuses a call and Python serves it
- **THEN** its row's `implementation` is `fallback`

#### Scenario: A probe under private logging

- **WHEN** the probe client calls while the ledger hides client names
- **THEN** its row still carries `probe`
