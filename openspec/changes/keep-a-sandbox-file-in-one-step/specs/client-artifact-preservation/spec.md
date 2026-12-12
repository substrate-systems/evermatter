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

#### Scenario: A one-request send carries no digest

- **WHEN** a send arrives with no `sha256` field
- **THEN** the server keeps its own hash of the received bytes

### Requirement: A no-length send on a sizeless ticket is admitted and capped while it streams

A send with no `Content-Length` on a ticket that declares no size SHALL be admitted on a personal server and a Cloud cell alike, because a Cloud gateway or a streaming proxy relays the body without one. The ticket's cap SHALL be enforced while the body streams.

#### Scenario: A send without Content-Length on a sizeless ticket

- **WHEN** a send arrives with no `Content-Length` on a ticket that declares no size
- **THEN** it is admitted, and a body over the ticket's cap is cut while it streams and the ticket takes another send

### Requirement: Evermatter serves the sender the line runs

A personal server SHALL serve the sender at `GET /upload/sessions/sender` with `Cache-Control: no-store`, filled with its caps and sentences from its own constants. The served line SHALL carry the SHA-256 of that exact sender and run the fetched file only when its digest matches. Otherwise it SHALL send nothing, print "Not kept this time:" with a reason that tells the sandbox's failure from Evermatter's refusal, and give curl's exit code in diagnostics.

#### Scenario: The sandbox cannot reach Evermatter

- **WHEN** the served line's fetch fails on the network, with curl exit 6, 7, 28, 35 or 56
- **THEN** it prints "Not kept this time: this sandbox could not reach Evermatter.", gives the status read, and exits non-zero

#### Scenario: The sandbox has no curl

- **WHEN** the shell that runs the served line finds no curl
- **THEN** it prints "Not kept this time: this sandbox has no curl.", gives the status read, and exits non-zero

#### Scenario: Evermatter refuses, or something else answers

- **WHEN** the fetch is refused with curl exit 22, or answers with a page whose SHA-256 is not the digest the line pins, even one that starts with the sender's marker
- **THEN** the line runs nothing and prints "Not kept this time: Evermatter refused this send."
- **AND** it gives the status read so an earlier attempt's save can be recovered

#### Scenario: The sandbox's request fails another way

- **WHEN** the fetch fails with a curl exit the line does not name, such as 60 behind a proxy that inspects TLS
- **THEN** the line runs nothing and prints "Not kept this time: this sandbox could not complete its request to Evermatter."
- **AND** its diagnostics give curl's exit code and the status read

#### Scenario: The sandbox has no hash tool

- **WHEN** the shell that runs the served line has neither `sha256sum` nor `shasum`
- **THEN** it runs nothing and prints "Not kept this time: this sandbox has no sha256sum or shasum."
- **AND** it gives the status read

#### Scenario: The sender is well formed

- **WHEN** the server serves the sender
- **THEN** `sh -n` accepts it and its first line is the marker

### Requirement: The client applies its shell permission policy

The client SHALL apply its normal shell permission policy when it runs `send.shell`. Evermatter SHALL leave that permission decision to the client.

#### Scenario: The agent runs the exact line

- **WHEN** an agent submits the served line to its shell
- **THEN** its client applies the same permission policy as for another shell command

### Requirement: The sender measures the file and picks its route

The sender SHALL measure the file before any byte moves. At or under the one-request cap it SHALL send one request with the ticket. Over it, on a personal server, it SHALL open one resumable session with the same ticket. A file over the session cap, or a file it cannot read, SHALL be refused with a plain sentence before any byte moves.

#### Scenario: A small file

- **WHEN** the sender measures the file at or under the one-request cap
- **THEN** it sends one request, and the server admits its `Content-Length` before the ticket is spent

#### Scenario: A file over the one-request cap

- **WHEN** the sender measures the file over the one-request cap on a personal server
- **THEN** it opens one resumable session with the ticket and sends the file in parts

#### Scenario: A file over the session cap

- **WHEN** the sender measures the file over the session cap
- **THEN** it refuses before any byte moves, names the cap, and says nothing was kept

### Requirement: A session accepts a save-bound ticket

On a personal server `POST /upload/sessions` SHALL accept a save-bound ticket with any `Upload-Length` up to the session cap. It SHALL check the owner's authority, the session hold quota, the allowance and disk room before it spends the ticket. Each refusal SHALL be typed, say nothing was kept, and leave the ticket usable.

#### Scenario: An opening reply is lost after the session is created

- **GIVEN** a save-bound ticket opened a parts session and its opening reply was lost
- **WHEN** the same ticket opens with the same length and digest while the issuing login remains authorised
- **THEN** the server returns the existing session and its original credentials
- **AND** no second session opens

#### Scenario: A non-owner's large file

- **WHEN** a non-owner's save-bound ticket opens a session
- **THEN** the session is refused with a typed reason before the ticket is spent, and the ticket still sends a file within the one-request cap

#### Scenario: The hold quota refuses at open

- **WHEN** a session's length would pass the login's session hold quota
- **THEN** the open is refused before the ticket is spent, and the ticket still works

### Requirement: An over-cap upload sends in parts that resume

A parts send SHALL put the file's digest in `Upload-Metadata`; only a parts send hashes the file. The sender SHALL keep a private resume folder named from a checksum of its ticket, holding the session location, secret, size and digest, and SHALL delete it on commit. A rerun SHALL resume at the offset the server reports. The last part SHALL commit the save on arrival.

#### Scenario: A send interrupted partway

- **WHEN** a parts send stops before its last part and the same line is run again
- **THEN** it resumes at the offset the server reports, and the save commits once when the last part lands

#### Scenario: The local file changed between runs

- **WHEN** the current file differs from the digest recorded at the start of the parts upload
- **THEN** the line reports that the file changed and sends nothing on this attempt
- **AND** it keeps the earlier session available and gives the `status` read

#### Scenario: No digest tool

- **WHEN** the sender must send parts and cannot hash the file
- **THEN** it prints "Not kept this time: this sandbox has no sha256sum or shasum." and exits non-zero without sending the file

### Requirement: One run of an upload at a time

The sender SHALL take a lock folder in its resume folder that records its process id. A second run while that process lives SHALL print "This upload is already running; wait for it to finish." and exit non-zero. A run that finds the recorded process gone SHALL rename the stale lock to a unique name before it takes a new one, so one rerun wins.

#### Scenario: A rerun while the first run lives

- **WHEN** the same line runs while its first run is still sending
- **THEN** the second run prints "This upload is already running; wait for it to finish." and sends nothing

#### Scenario: A rerun after the first run was killed

- **WHEN** the first run was killed mid-parts and the line runs again
- **THEN** the rerun takes the lock over, resumes, and the save commits

### Requirement: The session's state rides in a response header

A session's GET and HEAD answers SHALL carry its state in the `Exomem-Upload-State` header. A bound session's committed read SHALL answer the arrival save's verdict in that header as the upload's status names it: `saved`, `held`, `kept` or `unknown`. A held, kept or uncertain save SHALL never read `failed`. The sender SHALL read the state from the header and SHALL print the `status` read unless the state is `saved` and the outcome is readable.

#### Scenario: A bound session's committed read answers the save's verdict

- **WHEN** the sender polls a committed session whose arrival save ran
- **THEN** the header answers the save's verdict, and the sender exits on it

#### Scenario: A parts save that did not commit

- **WHEN** a parts send's arrival save is refused or its outcome is uncertain
- **THEN** the header reads `held` or `unknown`, never `failed`, and the sender prints the save's sentence and then the `status` read

#### Scenario: An expired parts session has a kept save

- **WHEN** the server keeps a parked save's file in intake
- **THEN** its upload status reads `waiting` with the retry step while the parts session lives
- **AND** if the parts session expires with the file still kept, the upload status reads `kept` and names the kept save
- **AND** a discarded file has no kept reference in the upload status

#### Scenario: A saved parts read has no readable outcome

- **WHEN** a session read carries `saved` and its outcome is unreadable
- **THEN** the sender prints that the outcome is unknown, names the status read, and exits non-zero

### Requirement: The send's HTTP status is its exit signal

A save-bound send SHALL return JSON with `outcome` first. It SHALL use 201 for a saved or reused file, 202 for a refused or uncertain save after accepting bytes, and 4xx or 5xx for a refused send that kept nothing. A personal sender SHALL read `Exomem-Upload-Outcome`. A Cloud sender SHALL read `Exomem-Upload-State`. The sender SHALL exit 0 only on 201 with a readable saved outcome.

#### Scenario: A committed save

- **WHEN** a one-request arrival save commits
- **THEN** the answer is 201 with a JSON body whose `outcome` says it was saved, and the line exits 0
- **AND** the personal line prints that sentence, and the Cloud line prints "Saved the file."
- **AND** the line prints diagnostics naming the status and the saved file's page or `cite`, with no hash, size or warnings

#### Scenario: A file an earlier save keeps

- **WHEN** a one-request arrival save finds the file's exact bytes already saved
- **THEN** the answer is 201 with a JSON body whose `outcome` says the file was already saved, and the line exits 0

#### Scenario: A refused save keeps the bytes

- **WHEN** a one-request arrival save is refused after the bytes are held
- **THEN** the answer is 202 with the refusal's `outcome`, and the line exits non-zero
- **AND** the Cloud line keeps that outcome in diagnostics so the assistant can give the reason if the save remains refused

#### Scenario: A one-request 201 has no readable outcome

- **WHEN** a personal or Cloud line cannot read an outcome from a 201 response
- **THEN** it prints that the outcome is unknown, names the status read, and exits non-zero

### Requirement: The send's reply leads with one plain outcome sentence

The sender SHALL run silent, with no progress meter and no raw HTTP. The send's reply SHALL lead with one plain outcome sentence. Ticket, hash, parts, resume and status details SHALL sit in a clearly marked diagnostics part below it.

#### Scenario: The outcome sentence says nothing technical

- **WHEN** the send's reply reports the outcome
- **THEN** its leading sentence holds no hash, ticket, status name or part count
- **AND** those details sit in a marked diagnostics part below it

### Requirement: The sender's own exits print a plain sentence

Each exit the sender or the Cloud line takes without a server reply SHALL print one plain sentence first: an unreachable server, a missing file, a failed part, and a timeout or dropped connection after bytes moved. An exit before any byte is sent SHALL lead with "Not kept this time:". The after-bytes sentence SHALL be "Whether it was saved is not known yet." Raw curl or HTTP text SHALL sit only in a marked diagnostics part, with the `status` read for an after-bytes exit.

#### Scenario: The local file is unavailable

- **WHEN** the served line runs and cannot read the file, including on a repeat
- **THEN** it prints "Not kept this time: the file could not be read."
- **AND** its diagnostics point to status for any earlier attempt

#### Scenario: The connection drops after bytes moved

- **WHEN** a send times out or the connection drops after bytes moved
- **THEN** the line prints "Whether it was saved is not known yet." and the `status` read sits in the diagnostics part

### Requirement: A spent ticket's refusal says the file may have been saved

A send refused on a spent or expired save-bound ticket SHALL answer "This upload was already used or has expired; it may have been saved." and mark `handoff_spent`, naming no `upload_files` remedy. The line SHALL print that sentence and name the `status` read in its diagnostics. A refused ticket with no live status record SHALL never say that it may have been saved.

#### Scenario: A rerun after the first send committed

- **WHEN** the line reruns a send whose ticket was already spent
- **THEN** the refusal says the upload was already used or has expired and may have been saved, names the `status` read, and names no `upload_files` remedy

#### Scenario: A ticket this server never issued

- **WHEN** a send carries a well-formed ticket that this server never issued
- **THEN** the refusal says "Not sent: this upload was never valid here, or it was already used; ask for a new upload." and never that it may have been saved

### Requirement: A Cloud cell keeps one inline one-request line

A Cloud `upload` reply SHALL serve one inline line. The line SHALL refuse an over-cap file before sending and name the cap and file size. It SHALL use one request, print a plain verdict, and preserve the gateway body in diagnostics. The run text SHALL say that a rerun sends the whole file. Curl 7.84.0 or later reads the upload verdict header. If the verdict is unreadable, the line SHALL give the status read.

#### Scenario: A measured file over the cell's cap

- **WHEN** the Cloud line measures the file over the cell's cap
- **THEN** it refuses before any byte moves and names the cap and the file's size

### Requirement: The Cloud line names the gateway's own answers

The Cloud line SHALL print a plain sentence for each answer the gateway gives itself: a refused ticket, a body too large, too many requests, a cell not ready, and a timeout. Too many requests and a cell not ready SHALL share one sentence that names no retry time. Every exit after which the file may be kept SHALL print the `status` read, including a refused ticket, a timeout, or an answer with no readable upload verdict.

#### Scenario: The gateway answers for itself

- **WHEN** the gateway answers 503 with a retry time in `Retry-After`
- **THEN** the line prints "Evermatter Cloud is unavailable. Try again later."

#### Scenario: The gateway refuses the ticket

- **WHEN** the gateway answers 401 for the line's ticket
- **THEN** the line prints "Evermatter Cloud refused this upload ticket." and gives the `status` read

### Requirement: A send that streams past its cap is cut and keeps its ticket

A send whose `Content-Length` exceeds its ticket's cap SHALL be refused before the ticket is spent. A body that streams past the cap with no length SHALL be cut mid-stream; the refusal SHALL name the cap, say nothing was kept and that the upload still works. The ticket SHALL take another send, up to `MAX_SENDS` sends.

#### Scenario: An over-cap stream on a Cloud ticket

- **WHEN** a send streams past the cell's cap with no `Content-Length`
- **THEN** it is cut, the refusal names the cap and says nothing was kept, and the ticket still works for a send within its cap
