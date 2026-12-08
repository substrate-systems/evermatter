## ADDED Requirements

### Requirement: A ticket's session finishes as its ticket's send does

A session that an `upload_files` ticket opens SHALL take its lane, hold, destination and import identity from the ticket, and SHALL require only the file name and SHA-256 in its metadata. It SHALL pass the room, free-disk and upload-allowance checks before it accepts a byte. Each part it accepts SHALL keep a destination ticket's status readable while the session lives. When its bytes match, it SHALL hold, save on arrival or publish as a one-request send under that ticket does.

#### Scenario: A held ticket's session

- **WHEN** a session that a held Evidence ticket opened receives every byte with the declared digest
- **THEN** its committed receipt is the held file that a one-request send returns

#### Scenario: A ticket that saves on arrival

- **WHEN** a session that a destination ticket opened receives every byte with the declared digest
- **THEN** its committed receipt is the stored file, and the ticket's status reports `saved`

#### Scenario: A session that outlasts its ticket's window

- **WHEN** a destination ticket's session takes its parts over three hours
- **THEN** the ticket's status still reports the upload as arriving

### Requirement: A ticket's session that keeps nothing settles its status

When a destination ticket's session ends with nothing kept, its status SHALL report `refused` or `failed` with the code and reason. A typed refusal before any session record SHALL restore the ticket when it can still be used, leaving `not_received` with `last_refusal` set. A settled status SHALL keep its outcome.

#### Scenario: Bytes that fail the declared digest

- **WHEN** a destination ticket's session receives every byte and the bytes fail the declared digest
- **THEN** the ticket's status reports `refused` with the code `UPLOAD_SHA256_MISMATCH` and its reason

#### Scenario: A cancelled session

- **WHEN** the agent deletes a destination ticket's session before it commits
- **THEN** the ticket's status reports `failed` with the code `UPLOAD_CANCELLED` and its reason

#### Scenario: An open refused at the live session limit

- **WHEN** a destination ticket's open is refused at the live session limit before any session record exists
- **THEN** the refusal does not report `handoff_spent`, the ticket is restored with its `last_refusal` set to `UPLOAD_SESSION_QUOTA`, and a later open can use it

### Requirement: A destination session's expiry keeps the save's uncertainty

A destination ticket's session that expires while receiving SHALL settle its status `failed` with nothing kept. One that expires while committing SHALL settle it `unknown`, because the save may have finished, with a reason that says to check before resending.

#### Scenario: A session that expires while receiving

- **WHEN** a destination ticket's session expires before every part arrives
- **THEN** the ticket's status reports `failed` with `UPLOAD_SESSION_EXPIRED` and a reason that says nothing was kept


#### Scenario: A session that expires while committing

- **WHEN** a destination ticket's session expires while its save is finishing
- **THEN** the ticket's status reports `unknown`, and its reason says the save may have finished and to check whether the file is already kept before resending


### Requirement: A ticket's parked save reports that it waits

When a destination ticket's session holds every byte and its hold or save fails with a retryable code, the session SHALL park as retryable and the ticket's status SHALL report `waiting` with the park's code, its reason and what retries the save. A later commit SHALL move the status to `saved` without them. When the session expires while it waits, the status SHALL report `failed` with the park's code.

#### Scenario: A save that waits for room

- **WHEN** a destination ticket's session receives every byte and the hold store has no room for them
- **THEN** the ticket's status reports `waiting` with the code `HELD_UPLOAD_NO_SPACE`, its reason and its retry hint, and reports `saved` once a retry commits

#### Scenario: A waiting save whose session expires

- **WHEN** a destination ticket's session expires while its save waits
- **THEN** the ticket's status reports `failed` with the park's code and a reason that says nothing was kept

### Requirement: Terminal destination status writes always land

A terminal destination status write — `saved`, `kept`, `held`, `failed`, `refused` or `unknown` — SHALL wait for the status lock until it lands. A non-terminal write MAY still skip when the lock or store is busy.

#### Scenario: A terminal write behind a busy lock

- **WHEN** a destination upload commits while its status lock is busy
- **THEN** its terminal status write waits for the lock and the status reports the terminal state

### Requirement: The send step reports a refused part

When the server refuses a part, so that the offset does not advance, the reply's `send` line SHALL print the HTTP status and the server's answer and SHALL exit with a non-zero status.

#### Scenario: A part refused as busy

- **WHEN** the server answers a part with 503 and a code and reason
- **THEN** the `send` line prints that status, code and reason and exits non-zero
