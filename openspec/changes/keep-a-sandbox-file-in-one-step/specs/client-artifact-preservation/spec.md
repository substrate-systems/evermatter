## ADDED Requirements

### Requirement: save_evidence takes an upload for a file on the client's disk

`save_evidence` SHALL accept the `upload` object `save_source` takes, with its one list of excluded and carried fields. `upload` SHALL exclude `files` and `content`, and each refusal SHALL name the field. The call SHALL validate `scope`, `category` and `description` at issue, with the declared file standing in for `files`. Its send SHALL save on arrival as an evidence destination send does.

#### Scenario: Proof on disk with no attachment

- **WHEN** an agent calls `save_evidence` with `scope`, `category` and `upload` naming a file on its disk
- **THEN** the reply issues an Evidence-bound ticket, and the send's reply carries the stored receipt

#### Scenario: upload excludes the byte fields

- **WHEN** an agent calls `save_evidence` with `upload` and `files`
- **THEN** the call is refused before any ticket and the refusal names the field

### Requirement: The save-bound send accepts a sha256 form field

A save-bound ticket's send SHALL accept a `sha256` form field beside `file`, `lane`, `hold` and `filename`. The server SHALL check a present `sha256` against the received bytes, and a mismatch SHALL refuse the send with `SOURCE_HASH_MISMATCH` and keep nothing. When the field is absent the server SHALL keep its own hash.

#### Scenario: The declared digest is wrong

- **WHEN** a send carries a `sha256` field that does not match the bytes
- **THEN** the send is refused with `SOURCE_HASH_MISMATCH` and nothing is saved

#### Scenario: The line computes no digest

- **WHEN** a send arrives with no `sha256` field
- **THEN** the server keeps its own hash of the received bytes

### Requirement: A no-length send on a sizeless ticket is refused before the claim

A send with no `Content-Length` on a ticket that declares no size SHALL be refused before the claim. It SHALL count toward none of the ticket's sends.

#### Scenario: A send without Content-Length on a sizeless ticket

- **WHEN** a send arrives with no `Content-Length` on a ticket that declares no size
- **THEN** it is refused before the claim and the ticket loses no send

### Requirement: The served line measures the file and picks its path

The served line SHALL measure the file itself. At or under the one-request cap it SHALL make one send, whose `Content-Length` the server SHALL admit before the claim. Over the cap on a personal server the same line SHALL open one resumable session with the ticket, whose `Upload-Length` the server SHALL admit before the claim.

#### Scenario: A file at or under the cap

- **WHEN** the served line measures the file at or under the one-request cap
- **THEN** it makes one send, and the server admits its `Content-Length` before the claim

#### Scenario: A file over the cap

- **WHEN** the served line measures the file over the one-request cap on a personal server
- **THEN** the same line opens one resumable session with the ticket
- **AND** the server admits the session's `Upload-Length` before the claim

### Requirement: A save-bound ticket authorises one send path

A save-bound ticket SHALL authorise either one send or one parts session, never both. Once a send is used or a parts session opens, the ticket SHALL refuse the other path.

#### Scenario: A parts session after a send

- **WHEN** a parts session is requested on a ticket whose send was already used
- **THEN** the session is refused

#### Scenario: A send after a parts session

- **WHEN** a single send arrives on a ticket whose parts session is open
- **THEN** the send is refused before the claim

### Requirement: An over-cap upload sends in parts that resume

On a personal server, a file the served line measures over the one-request cap SHALL be sent in parts through the resumable session. The line SHALL keep a resumable state file in a private temporary folder, named after the upload's status name and deleted on commit. A rerun SHALL resume from it and reuse its digest. The last part SHALL commit the save on arrival. An over-max declared `size_bytes` SHALL be refused at issue.

#### Scenario: A send interrupted partway

- **WHEN** a parts send stops before its last part and is run again
- **THEN** it resumes at the offset the server reports, and the save commits when the last part lands
- **AND** the state file lives in `${TMPDIR:-/tmp}`, readable only by the user

### Requirement: A parts send carries its own digest

The parts line SHALL put the digest it computes in `Upload-Metadata`, and `claim_upload` SHALL accept the send's digest when the ticket carries none.

#### Scenario: The resumed send supplies the digest

- **WHEN** a parts send's `Upload-Metadata` carries a digest on a ticket that binds none
- **THEN** `claim_upload` accepts it

### Requirement: The send's reply leads with one plain outcome sentence

The served line SHALL run silent, with no progress meter and no raw HTTP. The send's reply SHALL lead with one plain outcome sentence. Ticket, hash, parts, resume and status details SHALL sit in a clearly marked diagnostics part below it.

#### Scenario: The outcome sentence says nothing technical

- **WHEN** the send's reply reports the outcome
- **THEN** its leading sentence holds no hash, ticket, status name or part count
- **AND** those details sit in a marked diagnostics part below it

### Requirement: A Cloud cell refuses a declared over-cap upload at issue

A Cloud cell serves no parts send. An `upload` call whose declared `size_bytes` exceeds the cell's cap SHALL be refused at issue, before any byte moves. The refusal SHALL say plainly that nothing was kept and name the cap and the file's size. It SHALL say the file cannot be kept on Cloud yet.

#### Scenario: A file over the cell's cap on Cloud

- **WHEN** an agent calls `save_source` with `upload` declaring a file over the Cloud cell's cap
- **THEN** the call is refused at issue before any byte moves and no ticket is written
- **AND** the refusal says nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet

### Requirement: A Cloud cell refuses an over-cap send before the claim

On a Cloud cell, when `upload` declares no size the served line SHALL check the cell's cap before any byte moves and print the plain refusal for an over-cap file. The server SHALL refuse a send whose `Content-Length` exceeds the cap before the claim, and the ticket SHALL lose no send.

#### Scenario: The line refuses before it sends

- **WHEN** the served line on a Cloud cell measures the file over the cell's cap
- **THEN** it prints the refusal before any byte moves

#### Scenario: An over-cap send on a Cloud ticket

- **WHEN** a send arrives with a `Content-Length` over the cell's cap
- **THEN** it is refused before the claim and the ticket loses no send
