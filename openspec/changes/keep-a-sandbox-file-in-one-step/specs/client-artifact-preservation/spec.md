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

A save-bound ticket's send SHALL accept a `sha256` form field beside `file`, `lane`, `hold` and `filename`. The server SHALL check a present `sha256` against the received bytes, and a mismatch SHALL refuse the send with `SOURCE_HASH_MISMATCH` and keep nothing. When the field is absent the server SHALL keep its own hash.

#### Scenario: The declared digest is wrong

- **WHEN** a send carries a `sha256` field that does not match the bytes
- **THEN** the send is refused with `SOURCE_HASH_MISMATCH` and nothing is saved

#### Scenario: The line computes no digest

- **WHEN** a send arrives with no `sha256` field
- **THEN** the server keeps its own hash of the received bytes

### Requirement: The send's length gate moves ahead of the claim

A send with no `Content-Length` on a ticket that declares no size SHALL be refused before the ticket is spent. A send whose declared length exceeds its ticket's bound SHALL be refused before the ticket is spent.

#### Scenario: A send without Content-Length on a sizeless ticket

- **WHEN** a send arrives with no `Content-Length` on a ticket that declares no size
- **THEN** it is refused before the claim and the ticket stays unspent

### Requirement: An over-cap upload sends in parts that resume

On a personal server, an `upload` over the one-request cap SHALL serve steps that open a resumable session bound to the save and keep a resumable state file — named after the upload's status name, deleted on commit — in a private temporary folder (`${TMPDIR:-/tmp}`, readable only by the user). A rerun SHALL resume from that file and reuse its stored digest. The session's last part SHALL commit the save on arrival. A `size_bytes` over the session maximum SHALL be refused at issue.

#### Scenario: A send interrupted partway

- **WHEN** a parts send stops before its last part and is run again
- **THEN** it resumes at the offset the server reports, and the save commits when the last part lands

### Requirement: A parts send carries its own digest

The parts line SHALL put the digest it computes in `Upload-Metadata`, and `claim_upload` SHALL accept the send's digest when the ticket carries none.

#### Scenario: The resumed send supplies the digest

- **WHEN** a parts send's `Upload-Metadata` carries a digest on a ticket that binds none
- **THEN** `claim_upload` accepts it

### Requirement: A Cloud cell refuses an over-cap upload at issue

On a Cloud cell, which serves no parts send, an `upload` call whose `size_bytes` exceeds the cell's cap SHALL be refused at issue, before any byte moves. The refusal SHALL say plainly that nothing was kept, SHALL name the cap and the file's size, and SHALL say the file cannot be kept on Cloud yet.

#### Scenario: A file over the cell's cap on Cloud

- **WHEN** an agent calls `save_source` with `upload` declaring a file over the Cloud cell's cap
- **THEN** the call is refused at issue before any byte moves and no ticket is written
- **AND** the refusal says nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet
