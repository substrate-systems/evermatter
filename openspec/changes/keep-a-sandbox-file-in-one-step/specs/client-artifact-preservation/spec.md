## ADDED Requirements

### Requirement: save_evidence takes an upload for a file on the client's disk

`save_evidence` SHALL accept the `upload` object `save_source` takes, with its one list of excluded and carried fields. `upload` SHALL exclude `files` and `content`, and each refusal SHALL name the field. The call SHALL validate `scope`, `category` and `description` at issue, with the declared file standing in for `files`. Its send SHALL save on arrival as an evidence destination send does.

#### Scenario: Proof on disk with no attachment

- **WHEN** an agent calls `save_evidence` with `scope`, `category` and `upload` naming a file on its disk
- **THEN** the reply issues an Evidence-bound claim or ticket, and the send's reply carries the stored receipt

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

### Requirement: A no-length send on a sizeless ticket is refused before the ticket is spent

On a personal server, a send with no `Content-Length` on a ticket that declares no size SHALL be refused before the ticket is spent, and it SHALL count toward none of the ticket's sends. A Cloud cell's gateway relays the body as a stream with no `Content-Length`, so such a send SHALL be admitted and the cap SHALL be enforced while the body streams.

#### Scenario: A send without Content-Length on a sizeless ticket

- **WHEN** a send arrives with no `Content-Length` on a personal server's ticket that declares no size
- **THEN** it is refused before the ticket is spent and the ticket loses no send

#### Scenario: A Cloud send without Content-Length

- **WHEN** a send arrives with no `Content-Length` on a Cloud ticket
- **THEN** it is admitted, and a body over the ticket's cap is refused while it streams

### Requirement: The served line measures the file and takes its ticket

The served line SHALL measure the file itself and carry the cap of the path it may use. It SHALL refuse an over-cap file and a measured size that differs from a declared `size_bytes`, printing the plain refusal before any byte moves. On a personal server it exchanges claim plus size for the ticket a declared `size_bytes` issues: one send at or under the one-request cap, one resumable session over it. Each length SHALL be admitted before the ticket is spent.

#### Scenario: A file over the line's cap

- **WHEN** the served line measures the file over the cap of the path it may use
- **THEN** it refuses before any byte moves and prints the plain refusal

#### Scenario: A file of another size than declared

- **WHEN** the call declared `size_bytes` and the served line measures a different size
- **THEN** it refuses before any byte moves, says nothing was kept, and the ticket is unspent

#### Scenario: A file at or under the cap

- **WHEN** the served line measures the file at or under the one-request cap
- **THEN** the exchange returns a ticket for one send, and the server admits its `Content-Length` before the ticket is spent

#### Scenario: A file over the cap

- **WHEN** the served line measures the file over the one-request cap on a personal server
- **THEN** the exchange returns a ticket for one resumable session
- **AND** the server admits the session's `Upload-Length` before the ticket is spent

### Requirement: A save-bound claim exchanges once for its ticket

A save-bound claim SHALL carry no send rights, and no send route SHALL accept one. It SHALL count against the same per-login live-ticket limit as a ticket. On a personal server the exchange SHALL reuse the issue path a declared `size_bytes` takes and SHALL consume the claim. One claim SHALL yield one ticket of one kind. Admission, the Evidence allowance and the owner check on a parts send SHALL run at the exchange, before any byte moves.

#### Scenario: A claim takes a live-ticket slot

- **WHEN** a login already holds its per-login live-ticket limit
- **THEN** a call that would write a save-bound claim is refused, as a ticket-issuing call is

#### Scenario: The claim exchanges once

- **WHEN** the served line exchanges a claim with the measured size
- **THEN** the claim is consumed and the exchange returns the ticket the size needs

#### Scenario: A second exchange is refused

- **WHEN** a claim is presented for exchange a second time
- **THEN** it is refused and no ticket is written

#### Scenario: A claim alone cannot send

- **WHEN** a send or a session arrives bearing a claim instead of a ticket
- **THEN** it is refused before any byte is received

#### Scenario: A non-owner's large file is refused at exchange

- **WHEN** a claim whose principal is not the owner is exchanged with a size over the one-request cap
- **THEN** the exchange is refused before any byte moves, and the line prints one plain sentence

#### Scenario: Allowance and admission run at exchange

- **WHEN** a claim is exchanged for a ticket
- **THEN** the session's admission and the Evidence allowance are checked before the ticket is written

### Requirement: The exchange takes the claim before it issues the ticket

The exchange SHALL remove the claim under the ticket store's lock before it runs the issue path, so the claim never counts against its own exchange. A refused issue SHALL put the claim back, usable as before. Two exchanges of one claim SHALL yield one ticket.

#### Scenario: An exchange at the limit succeeds

- **WHEN** a login holds one ticket fewer than its live-ticket limit, plus the claim, and exchanges the claim
- **THEN** the exchange issues the ticket

#### Scenario: Concurrent exchanges yield one ticket

- **WHEN** the served line runs twice and both runs exchange the same claim at once
- **THEN** one exchange returns a ticket and the other is refused, and one save results

#### Scenario: A refused issue keeps the claim

- **WHEN** the issue path refuses an exchange
- **THEN** the claim is back in the store and a later exchange can use it

### Requirement: The claim exchange answers in response headers

The claim exchange SHALL answer in response headers that carry the token, its kind and the send target, which the served line SHALL read with `curl -D`. A refusal SHALL lead its JSON body with a plain `outcome` sentence, which the line reads without a JSON parser.

#### Scenario: The exchange answers in headers

- **WHEN** the served line exchanges a claim
- **THEN** the token, its kind and the send target arrive in response headers
- **AND** the line reads them with `curl -D`

#### Scenario: A refused exchange prints its sentence

- **WHEN** the exchange refuses a claim
- **THEN** the refusal's body leads with the plain `outcome` sentence, and the line reads and prints it

### Requirement: An over-cap upload sends in parts that resume

On a personal server, a file measured over the one-request cap SHALL be sent in parts through the resumable session its ticket opens. The line SHALL keep a resumable state file in a private temporary folder, named after the upload's status name and deleted on commit. A rerun SHALL resume from it and reuse its digest. The last part SHALL commit the save on arrival. An over-max `size_bytes`, declared or measured, SHALL be refused at issue.

#### Scenario: A send interrupted partway

- **WHEN** a parts send stops before its last part and is run again
- **THEN** it resumes at the offset the server reports, and the save commits when the last part lands
- **AND** the state file lives in `${TMPDIR:-/tmp}`, readable only by the user

### Requirement: The session's state rides in a response header

A session's GET and HEAD answers SHALL carry its state in the `Exomem-Upload-State` header. A bound session's committed read SHALL answer `saved` or `failed` for the arrival save's verdict in that header. The served line SHALL read the state from the `curl -D` header dump, never by matching the body.

#### Scenario: The settle poll reads the header

- **WHEN** the parts line polls the session after the last part
- **THEN** the state arrives in the `Exomem-Upload-State` header and the line reads it from the header dump

#### Scenario: A bound session's committed read answers the save's verdict

- **WHEN** the parts line polls a committed session whose arrival save ran
- **THEN** the header answers `saved` or `failed` for the save's verdict, and the line exits on it

### Requirement: A committed arrival save answers its state in a response header

A one-send 2xx answer whose arrival save committed SHALL carry `Exomem-Upload-State: saved`. The served line SHALL decide its exit from the `curl -D` header dump, never by matching a word in the body.

#### Scenario: The one-send exit reads the header

- **WHEN** a one-send arrival save commits
- **THEN** the answer carries `Exomem-Upload-State: saved` and the line exits on it

#### Scenario: A refused arrival save sets no saved state

- **WHEN** a one-send arrival save is refused
- **THEN** the answer carries no `saved` state and the line exits non-zero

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

### Requirement: The served line's own exits print a plain sentence

Each exit the served line takes without a server reply SHALL print one plain sentence first. That covers an unreachable server, a missing file, a failed part, and a timeout or dropped connection after bytes moved. The after-bytes sentence SHALL say "Whether it was saved is not known yet." Raw curl or HTTP text SHALL sit only in a marked diagnostics part, with the `status` read for an after-bytes exit.

#### Scenario: The server is unreachable

- **WHEN** the served line cannot reach Evermatter
- **THEN** it prints "Not sent: this sandbox could not reach Evermatter. Nothing was kept." before any diagnostics

#### Scenario: The file is missing

- **WHEN** the served line is run against a file that is not there
- **THEN** it prints a plain sentence saying the file was not found and nothing was kept

#### Scenario: The connection drops after bytes moved

- **WHEN** a send times out or the connection drops after bytes moved
- **THEN** the line prints "Whether it was saved is not known yet." and the `status` read sits in the diagnostics part

#### Scenario: A part fails

- **WHEN** a part of a resumable send fails
- **THEN** the line prints a plain sentence that the file is not kept yet, with the part detail in diagnostics

### Requirement: A spent credential's refusal says the file may have been saved

A claim refused on a spent or save-bound credential SHALL answer the outcome "This upload was already used or has expired; it may have been saved." and mark `handoff_spent`; a bound send's refusal SHALL never name `upload_files` as the remedy. The served line SHALL print the answer's own `outcome` or the same sentence, and SHALL name the upload's `status` read in its diagnostics line.

#### Scenario: A rerun after the first send committed

- **WHEN** the served line reruns a send whose ticket was already spent
- **THEN** the refusal says the upload was already used or has expired and may have been saved, names the `status` read, and names no `upload_files` remedy

### Requirement: A Cloud cell refuses an over-cap upload before a byte moves

A Cloud cell serves no parts send, so a sizeless `upload` call SHALL issue the one-request ticket at once, capped at the cell's cap. A declared `size_bytes` over that cap SHALL fail at issue. The served line SHALL carry the cap and SHALL refuse an over-cap file before any byte moves, printing the plain refusal. The refusal SHALL say nothing was kept, name the cap and the file's size, and say the file cannot be kept on Cloud yet.

#### Scenario: A file over the cell's cap on Cloud

- **WHEN** an agent calls `save_source` with `upload` declaring a file over the Cloud cell's cap
- **THEN** the call is refused at issue before any byte moves and no claim or ticket is written
- **AND** the refusal says nothing was kept, names the cap and the file's size, and says the file cannot be kept on Cloud yet

#### Scenario: A sizeless call on Cloud issues its ticket at once

- **WHEN** an agent calls `save_evidence` with `upload` carrying only `filename` on a Cloud cell
- **THEN** the reply issues the one-request ticket at once, capped at the cell's cap, and no claim is written

#### Scenario: A measured file over the cell's cap on Cloud

- **WHEN** the served line on a Cloud cell measures the file over the cell's cap
- **THEN** the line refuses before any byte moves and prints the plain refusal

### Requirement: A Cloud cell refuses an over-cap send before the ticket is spent

On a Cloud cell the server SHALL refuse a send whose `Content-Length` exceeds the cell's cap before the ticket is spent. The ticket SHALL lose no send.

#### Scenario: An over-cap send on a Cloud ticket

- **WHEN** a send arrives with a `Content-Length` over the cell's cap
- **THEN** it is refused before the ticket is spent and loses no send
- **AND** the ticket still works for a send within its cap
