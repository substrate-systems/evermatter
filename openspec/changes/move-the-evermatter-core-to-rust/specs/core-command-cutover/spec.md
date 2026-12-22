# Spec Delta

## Purpose

Define how a public command moves from the Python implementation to the Rust core, what evidence the move needs, and how the command goes back.

## ADDED Requirements

### Requirement: A command moves to the core whole

The core SHALL compute a command that it serves from the command's arguments to the content of its reply. A Python stage MUST NOT supply an intermediate result to a command that the core serves. A command that Python serves MUST NOT commit rows through the core's writer. When the core cannot decide a request, it SHALL refuse the whole request before it does any work, and Python SHALL serve it whole.

#### Scenario: The core cannot decide a caller's request

- **WHEN** the core receives a request from a caller whose permissions it does not yet support
- **THEN** it refuses the request with a counted reason and writes nothing
- **AND** Python serves the same request from its start

### Requirement: Conformance with Python precedes the switch

A command SHALL switch to the core only after its results match Python's on the conformance corpus and, for a read, in live shadow. The comparison SHALL cover the reply and every effect of the command, including receipts. A difference in what a caller may see SHALL block the switch, whatever the overall match rate is. An uncompared or unported case SHALL count as neither matched nor passed.

#### Scenario: One case shows a withheld item

- **WHEN** every case but one matches, and in that case the core's reply names an item that Python withholds
- **THEN** the command does not switch

#### Scenario: A write command is compared

- **WHEN** the same sequence of writes runs through both implementations on twin vaults
- **THEN** the canonical rows, the derived rows and the content of each receipt are equal, apart from the declared generated identifiers and times
- **AND** both receipt chains pass the verifier

### Requirement: Either implementation can open the store until retirement

Until Python's core paths retire, both implementations SHALL read and write the same schema version, vault files and sidecars. A release that changes the core's writer SHALL first prove that Python can take the store over: the receipt chain verifies, the integrity check passes, and Python serves the next write. A schema migration that only the core performs SHALL NOT ship before the owner approves retirement.

#### Scenario: A write command goes back to Python

- **WHEN** the switch of a write command goes from `on` to `off`
- **THEN** Python serves the next write without a store migration
- **AND** it rebuilds the derived rows of every page that the core wrote since the switch

#### Scenario: A migration arrives before retirement

- **WHEN** a release contains a schema migration that Python cannot perform or read, and retirement has no approval
- **THEN** the release does not ship
