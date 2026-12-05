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
