## ADDED Requirements

### Requirement: Whole-vault background passes run in a low-priority child process

A whole-vault background pass SHALL run in a supervised child process at lower CPU priority than the request process, where the platform allows it. A pass stays in the request process only when the pass inventory names a reason. A child SHALL keep a progress floor, so a busy service slows background work but never stops it. A setting SHALL return each moved pass to the request process.

#### Scenario: The freshness reconcile runs in the child

- **WHEN** the service serves requests and the freshness reconcile is due
- **THEN** the reconcile runs in the child process
- **AND** the request process runs no reconcile thread

#### Scenario: A stopped child loses no work

- **WHEN** the child process stops in the middle of a pass
- **THEN** the next child resumes the pass
- **AND** the store applies no write of the pass twice

### Requirement: A moved pass reaches the request process only through the store

A moved pass SHALL send its writes to the store as ordinary store requests. When the request process uses a pass's product from memory, the child SHALL publish that product as rows. The request process SHALL read those rows in bounded steps, never in one load that holds the GIL.

#### Scenario: The child imports an outside edit through a store request

- **WHEN** the reconcile in the child finds an outside edit
- **THEN** the child imports the edit through an ordinary store request

#### Scenario: A background build does not stretch a request stage

- **WHEN** the child builds the store corpus product while activation runs on the harness corpora
- **THEN** the activation lexical stage's p95 is at most 1.5 times its p95 with no build running
