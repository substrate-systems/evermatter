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

When a destination ticket's session ends with nothing kept, the ticket's status SHALL report `refused` or `failed` with the code and reason, as a refused one-request send does. This SHALL hold when the bytes fail the declared digest, when the session is cancelled, and when the open is refused after the claim in a way that cannot restore the ticket. A typed open refusal raised before any session record SHALL restore the ticket, and the status SHALL remain `not_received` with `last_refusal` set to the refusal's code. A status that already reports an outcome SHALL keep it.

#### Scenario: Bytes that fail the declared digest

- **WHEN** a destination ticket's session receives every byte and the bytes fail the declared digest
- **THEN** the ticket's status reports `refused` with the code `UPLOAD_SHA256_MISMATCH` and its reason

#### Scenario: A cancelled session

- **WHEN** the agent deletes a destination ticket's session before it commits
- **THEN** the ticket's status reports `failed` with the code `UPLOAD_CANCELLED` and its reason

#### Scenario: An open refused at the live session limit

- **WHEN** a destination ticket's open is refused at the live session limit before any session record exists
- **THEN** the refusal does not report `handoff_spent`, the ticket is restored with its `last_refusal` set to `UPLOAD_SESSION_QUOTA`, and a later open can use it

### Requirement: A ticket's parked save reports that it waits

When a destination ticket's session holds every byte and parks its save as retryable, the ticket's status SHALL report `waiting` with the park's code, its reason and what retries the save. A later commit SHALL move the status to `saved` without them. When the session expires while it waits, the status SHALL report `failed` with the park's code.

#### Scenario: A save that waits for room

- **WHEN** a destination ticket's session receives every byte and the hold store has no room for them
- **THEN** the ticket's status reports `waiting` with the code `HELD_UPLOAD_NO_SPACE`, its reason and its retry hint, and reports `saved` once a retry commits

#### Scenario: A waiting save whose session expires

- **WHEN** a destination ticket's session expires while its save waits
- **THEN** the ticket's status reports `failed` with the park's code and a reason that says nothing was kept

### Requirement: The send step reports a refused part

When the server refuses a part, so that the offset does not advance, the reply's `send` line SHALL print the HTTP status and the server's answer and SHALL exit with a non-zero status.

#### Scenario: A part refused as busy

- **WHEN** the server answers a part with 503 and a code and reason
- **THEN** the `send` line prints that status, code and reason and exits non-zero
