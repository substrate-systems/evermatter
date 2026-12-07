## ADDED Requirements

### Requirement: save_evidence takes an upload for a file on the client's disk

`save_evidence` SHALL accept the `upload` object `save_source` takes. `upload` SHALL exclude `files`, `adoption`, `archive` and `transcriptions`, and the refusal SHALL name the field. The call SHALL validate `scope`, `category` and `description` at issue, and its send SHALL save on arrival as an evidence destination send does.

#### Scenario: Proof on disk with no attachment

- **WHEN** an agent calls `save_evidence` with `scope`, `category` and `upload` naming a file on its disk
- **THEN** the reply issues an Evidence-bound ticket, and the send's reply carries the stored receipt

#### Scenario: upload excludes the byte fields

- **WHEN** an agent calls `save_evidence` with `upload` and `files`
- **THEN** the call is refused before any ticket and the refusal names the field

### Requirement: The save-bound send accepts a sha256 form field

A save-bound ticket's send SHALL accept an optional `sha256` form field beside `file`, `lane` and `hold`. The server SHALL check it against the received bytes; a mismatch SHALL refuse the send with `SOURCE_HASH_MISMATCH`. A `sha256` that differs from the ticket's bound digest SHALL refuse the send.

#### Scenario: The declared digest is wrong

- **WHEN** a send carries a `sha256` field that does not match the bytes
- **THEN** the send is refused with `SOURCE_HASH_MISMATCH` and nothing is saved

### Requirement: A save-bound send declares its length

A save-bound ticket's send SHALL carry `Content-Length`. A request without it SHALL be refused before the ticket is spent, as SHALL a request whose declared length exceeds the ticket's bound.

#### Scenario: A send without Content-Length

- **WHEN** a save-bound send arrives with no `Content-Length`
- **THEN** it is refused and the ticket stays unspent

### Requirement: An over-cap upload sends in parts that resume

On a personal server, an `upload` whose `size_bytes` exceeds the one-request cap SHALL serve steps that open a resumable session bound to the save and keep a resumable state file in a private temporary folder, so an interrupted send resumes at the offset the server reports. The session's last part SHALL commit the save on arrival. A `size_bytes` over the session maximum SHALL be refused at issue.

#### Scenario: A send interrupted partway

- **WHEN** a parts send stops before its last part and is run again
- **THEN** it resumes at the offset the server reports, and the save commits when the last part lands

### Requirement: A Cloud cell refuses an over-cap upload at issue

On a Cloud cell, which serves no parts send, an `upload` call whose `size_bytes` exceeds the cell's cap SHALL be refused before any ticket is written, and the refusal SHALL name the cap.

#### Scenario: A file over the cell's cap on Cloud

- **WHEN** an agent calls `save_source` with `upload` declaring a file over the Cloud cell's cap
- **THEN** the call is refused at issue, the refusal names the cap, and no ticket is written
