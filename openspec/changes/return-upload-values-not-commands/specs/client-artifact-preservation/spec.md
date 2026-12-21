## ADDED Requirements

### Requirement: An upload, download or import reply returns values and no command

An upload reply, a download reply and an import reply SHALL return values and SHALL NOT return a command, script text or a link to either. No reply SHALL carry a field named `shell`, `cli`, `argv`, `run` or `recipe`, at any depth. A reply SHALL keep its leading `outcome` sentence and its marked diagnostics part.

#### Scenario: Every reply of the three kinds

- **WHEN** a test reads the replies of `save_source` and `save_evidence` with `upload`, `upload_files` in its single and batch forms, `transfer_artifact` with operation `upload`, the Cloud download, the image-view refusal and the gateway's import and status views
- **THEN** each reply holds values only

#### Scenario: A reply carries no command field

- **WHEN** a test issues each reply the requirement names, on a personal server and on a Cloud cell
- **THEN** no reply carries a key named `shell`, `cli`, `argv`, `run` or `recipe` at any depth
- **AND** each upload reply carries `send`

#### Scenario: A download names its path and no command

- **WHEN** an agent asks a Cloud cell for an original that needs the signed-in download
- **THEN** the reply carries the file's `path` as a value and carries no `next_step` command

#### Scenario: Images are not shown here

- **WHEN** an agent asks a Cloud cell to show an image and the cell cannot
- **THEN** the refusal says that images are not shown here and carries the file's `path` as a value, and it names no command

### Requirement: An upload reply's send object holds four values

An upload reply SHALL carry `send` with `url`, `ticket`, `path` and `part_bytes`, and SHALL add `page` where the lane has a send page. `url` SHALL be the session creation URL. `path` SHALL be the absolute path the caller declared, unchanged. `part_bytes` SHALL be the largest part the server accepts. A batch reply SHALL carry one `send` object for each item, in the order of the request.

#### Scenario: A Cloud reply has no page

- **WHEN** a Cloud cell issues an upload reply
- **THEN** the reply carries `send` and no `page`, because Cloud has no send page

#### Scenario: A save with upload

- **WHEN** an agent calls `save_source` with `upload` naming an absolute path
- **THEN** the reply leads with "The file is not kept yet." and carries `send` with the four values
- **AND** `send.path` equals the declared path

#### Scenario: A batch

- **WHEN** an agent calls `upload_files` with `uploads` of three items
- **THEN** the reply lists three `send` objects in the order given, and no batch field holds a command

#### Scenario: A lane with a send page

- **WHEN** an agent asks for an Evidence ticket on a personal server
- **THEN** the reply carries `page` beside `send`

### Requirement: One packaged block sends every upload

The skill package SHALL hold one fixed client block in POSIX `sh` and `curl` that speaks tus 1.0.0. It SHALL fit 1,200 characters and take the four `send` values as arguments. It SHALL hash the file, create a session with the ticket, send parts of `part_bytes` from the server's offset, read the session's state and print the reply's `outcome`. It SHALL send every file size on this one path and SHALL exit 0 only when the state reads saved.

#### Scenario: A large file is cut and resumed

- **GIVEN** an agent holds a file of many parts and its `send` values
- **WHEN** the block is cut after the offset passes 0, and the same block runs again with the same values
- **THEN** the second run sends only the parts after the server's offset, and prints the saved sentence, and exits 0
- **AND** the receipt's SHA-256 equals the file's

#### Scenario: A small file

- **WHEN** the block sends a file smaller than one part
- **THEN** it creates a session, sends one part and prints the saved sentence, on the same path as a large file

#### Scenario: The block fits its budget

- **WHEN** packaging builds the block
- **THEN** its text holds at most 1,200 characters and no placeholder

### Requirement: The block resumes from a record kept under the ticket's hash

The block SHALL keep a private record under the SHA-256 of the ticket, holding the session location, the session secret, the file's size and its digest. A rerun SHALL reopen that record and make no second create. A rerun after the ticket expired SHALL resume from the record and send no ticket. A rerun SHALL check the file's digest against the record before it sends a byte.

#### Scenario: A rerun after the ticket expired

- **WHEN** a cut send is rerun after the ticket's life ended, so a new create would be refused
- **THEN** the block makes no create, resumes from the kept record and the server's offset, and the file is saved

#### Scenario: The file changed between runs

- **WHEN** the file's digest differs from the record's digest on a rerun
- **THEN** the block sends no byte, prints "Not kept this time: the file changed.", and exits non-zero

### Requirement: The block's protocol constants come from one source

Packaging SHALL fill the block's protocol constants from `src/evermatter/upload_sessions.py`: the tus version, the header names, the metadata keys and the state header. No file SHALL hold a hand-kept copy of a constant. A scaffold reference file SHALL hold the block with placeholders, and every edition and zip SHALL carry the filled text.

#### Scenario: A constant changes

- **WHEN** a protocol constant in `upload_sessions.py` changes
- **THEN** the next package build carries the new value in every edition, with no edit to the block's source

#### Scenario: A stale copy

- **WHEN** a generated copy of the block differs from the build's output
- **THEN** the packaging check fails and names the copy

### Requirement: The agent runs the packaged block under its client's shell policy

The agent SHALL run the block as a shell command that its client applies its normal shell permission policy to. Evermatter SHALL leave that permission decision to the client. Tool text and skill text SHALL say that a client that blocks the command means the file is not kept, and the agent SHALL report only that outcome.

#### Scenario: The client blocks the shell

- **WHEN** a client refuses to run the block
- **THEN** the agent says that the file was not saved because the client blocked the upload, and it names no step

### Requirement: The block's own exits print one plain sentence

Each exit that the block takes without a server reply SHALL print one plain sentence. An exit before any byte moves SHALL lead with "Not kept this time:" and name the cause: no `curl`, no `sha256sum` or `shasum`, a file that cannot be read, or a file that changed. An exit after bytes moved, such as a dropped connection or an unreadable reply, SHALL print "Whether it was saved is not known yet." and exit non-zero. The block SHALL print raw `curl` or HTTP text nowhere.

#### Scenario: The sandbox has no curl

- **WHEN** the shell that runs the block finds no `curl`
- **THEN** it prints "Not kept this time: this sandbox has no curl." and exits non-zero

#### Scenario: The sandbox has no hash tool

- **WHEN** the shell has neither `sha256sum` nor `shasum`
- **THEN** it sends nothing and prints "Not kept this time: this sandbox has no sha256sum or shasum."

#### Scenario: The connection drops after bytes moved

- **WHEN** a part's request fails after some bytes moved and a retry fails too
- **THEN** the block prints "Whether it was saved is not known yet." and exits non-zero
- **AND** the agent reads `uploads.status` with the reply's `diagnostics.status`

### Requirement: Two runs of one upload do not corrupt it

A second run of the block on the same ticket while the first run sends SHALL NOT corrupt the session. The server SHALL refuse a part at a stale offset, and the block SHALL read the offset again before it sends another part. The block SHALL take no lock.

#### Scenario: A rerun while the first run lives

- **WHEN** the same block runs twice at once on one file
- **THEN** the session's bytes equal the file's, and one run prints the saved sentence

### Requirement: Every upload ticket opens a session

A ticket that an upload tool issues SHALL open one resumable session, whatever the file's size within the per-file limit. The session SHALL end as a one-request send under the same ticket ends: a held file, a save to the ticket's destination, or a published Source.

#### Scenario: Held Evidence

- **WHEN** an agent sends held Evidence with the block
- **THEN** the session ends as a held file with the declared digest and size, and `save_evidence` with that file stores the exact bytes

#### Scenario: An Evidence ticket that names its destination

- **WHEN** an agent sends Evidence with a scope and a category
- **THEN** the session saves the file there and the ticket's status reports `saved` with the same digest

#### Scenario: An import archive

- **WHEN** an agent sends an import archive with the block
- **THEN** `imports.file` with the ticket's token finds the archive and unpacks its files

#### Scenario: A file above the old 2 GiB session default

- **WHEN** the per-file setting is unset and an agent declares an Evidence file of 3 GiB
- **THEN** the listener opens a session for the declared length

#### Scenario: A send page ticket above the request limit without a digest

- **WHEN** an agent asks for an Evidence ticket with a destination and no `expected_sha256`, for a file above the request limit
- **THEN** `upload_files` refuses with `INVALID_UPLOAD_HANDOFF`
- **AND** the reason says that the agent's block sends the file in parts with its digest, or that the person can run `evermatter attach` on the server

### Requirement: A cell with sessions off refuses upload at issue

A Cloud cell that does not serve upload sessions SHALL refuse `upload` when it issues the reply. The refusal SHALL lead with an `outcome` that says the cell cannot take a file upload yet. It SHALL issue no ticket and SHALL carry no command. The refusal SHALL NOT point to a second client path.

#### Scenario: A cell with sessions off

- **WHEN** an agent calls `save_source` with `upload` on a Cloud cell whose session switch is off
- **THEN** the call is refused with an `outcome` that says the cell cannot take a file upload yet, and no ticket is written

#### Scenario: The same call on a cell with sessions on

- **WHEN** the same call runs on a Cloud cell that serves sessions
- **THEN** the reply issues a ticket and `send` values

### Requirement: An older skill is told to update

A server reply SHALL work with a skill that still looks for `send.shell`. The tool description SHALL say that an upload reply carries `send` values, that a skill which asks for `send.shell` is out of date, and that the plugin needs an update. A current skill that finds a reply without `send.ticket` SHALL say that the server needs an update and SHALL NOT guess a command.

#### Scenario: An older skill reads a new reply

- **WHEN** an agent with an older skill calls `save_source` with `upload` and finds no `send.shell`
- **THEN** it reads the tool description, which says to update the plugin, and tells the person that the plugin needs an update

#### Scenario: A current skill meets an older server

- **WHEN** an agent with the current skill receives a reply with no `send.ticket`
- **THEN** it tells the person that the server needs an update and runs nothing

### Requirement: The served sender is gone

A personal server, a Cloud cell and the gateway SHALL NOT serve `GET /upload/sessions/sender`. No reply SHALL carry a digest for a sender. `infra/contracts/cloud-upload-sessions-v1.json` SHALL hold no `sender` path, method or proof purpose. The package SHALL hold no `upload_sender.sh`. Both repositories SHALL load the same contract bytes in their tests.

#### Scenario: The sender route

- **WHEN** a client requests `GET /upload/sessions/sender` on the cell or through the gateway
- **THEN** the answer is a 404

#### Scenario: The contract

- **WHEN** both repositories' contract tests load the contract file
- **THEN** it holds no `sender` entry, and the tests pass on the same bytes

### Requirement: The gateway answers its own upload refusals with an outcome

The Cloud gateway SHALL answer each upload refusal that it makes itself with a JSON body that leads with `outcome`. This covers a refused ticket, a body too large, too many requests, a cell not ready, a timeout and an ended session. Too many requests and a cell not ready SHALL share one sentence that names no retry time. A refused ticket SHALL say that the upload may have been saved.

#### Scenario: The gateway is busy

- **WHEN** the gateway answers 429 or 503 to a part
- **THEN** the body leads with "Evermatter Cloud is unavailable. Try again later." and the block prints that sentence

#### Scenario: The gateway refuses the ticket

- **WHEN** the gateway answers 401 for the ticket at create
- **THEN** the body leads with "Evermatter Cloud refused this upload ticket." and says that the upload may have been saved, and the block prints it

### Requirement: Cloud downloads and imports name a pinned command in skill text

The skill SHALL name `uvx evermatter@<exomem-release>` with the `cloud download` and `cloud import` subcommands. Packaging SHALL fill `<exomem-release>` with the package's own release. No server reply SHALL return that command. No shipped text SHALL name `uvx evermatter` or `pip install evermatter` without a pinned release.

#### Scenario: The skill names a download

- **WHEN** packaging builds the skill
- **THEN** the download text names the pinned command with the real release, and the install lint accepts it

#### Scenario: An unpinned install

- **WHEN** a shipped document names an unpinned `uvx evermatter` command
- **THEN** the build fails and names the file

## MODIFIED Requirements

### Requirement: The upload handoff advertises resumable sessions

On a server that serves upload sessions, `transfer_artifact(operation="upload")` for the Evidence lane SHALL return a `resumable` object beside `upload_url`. The object SHALL name the session creation URL, the protocol and its version, the header that a client resends on every later request, the most bytes that one request may carry, the most bytes that one session may hold and the `Upload-Metadata` keys that creation requires. It SHALL carry no link to a recipe and no command. The token that the handoff mints SHALL create a session through the same credential check and lane binding that `/upload` applies. Session creation SHALL refuse a request that lacks an advertised key with `INVALID_UPLOAD`, name every missing key, and open no session. A Sources-lane bearer handoff SHALL advertise sessions when the same listener serves Source upload sessions.

#### Scenario: An agent with a shell uploads a file larger than the proxy edge cap
- **WHEN** an agent calls `transfer_artifact(operation="upload")`, creates a session at the advertised URL with the minted token, sends the file in parts and loses the connection once
- **THEN** it continues from the offset that the server reports
- **AND** the receipt names the SHA-256 of the whole file

#### Scenario: Creation lacks a required metadata key
- **WHEN** a client creates a session without one of the advertised `Upload-Metadata` keys
- **THEN** creation is refused with `INVALID_UPLOAD` that names every missing key, and no session opens

#### Scenario: A Sources-lane handoff
- **WHEN** an agent mints a bearer upload capability for the Sources lane on a listener that serves sessions
- **THEN** the handoff advertises the Source session metadata and the resulting session preserves a Source

#### Scenario: The handoff carries no recipe
- **WHEN** a handoff advertises resumable sessions
- **THEN** its `resumable` object holds no `recipe` field and no link to documentation on a mutable branch

### Requirement: The upload handoff has an import lane

`upload_files` SHALL accept the lane `import` on a personal server, which SHALL imply a held upload and require `expected_sha256`. An Exomem Cloud principal SHALL be refused with `UPLOAD_LANE_UNAVAILABLE`, which names `exomem cloud import`. The reply SHALL keep the handoff descriptor and add `send`, the values for the packaged block, and `next`, the `manage_memory` `imports.file` call with the descriptor's token as `upload`. It SHALL carry no shell line.

#### Scenario: Import bytes keep their own rules

- **WHEN** an import archive is held
- **THEN** only `imports.file` redeems it, for the session that holds it, and it charges no media allowance
- **AND** the bearer upload routes and `exomem attach` do not accept the lane
- **AND** the held upload keeps the held-upload cap, count and one-hour life

#### Scenario: An import upload is admitted over a full media allowance

- **WHEN** the media allowance is exhausted and an agent sends an archive with the lane `import`
- **THEN** the upload is held, and an upload with the lane `source` of the same size is refused with `MEDIA_ALLOWANCE_EXCEEDED`

#### Scenario: Exomem Cloud refuses the lane

- **WHEN** a Cloud principal calls `upload_files` with the lane `import`
- **THEN** the call is refused with `UPLOAD_LANE_UNAVAILABLE`, which names `exomem cloud import`, and no ticket is issued

#### Scenario: The reply names both steps

- **WHEN** an agent calls `upload_files` with the lane `import`
- **THEN** the reply carries `send` values and a `next` that names the `imports.file` call with the descriptor's token
- **AND** the reply holds no shell line

### Requirement: A batch routes each item by its own lane

When `upload_files` receives `uploads`, each item SHALL receive the same ticket and `send` values that a single call gives it. The batch pre-check SHALL refuse only what a single call would refuse for that item. The batch reply SHALL carry one `send` object for each item and no batch `shell` or `cli`. The batch SHALL remain all-or-none, with its disk-floor and hold-quota admission over the full sizes.

#### Scenario: A mixed batch sends in parts and in one request

- **WHEN** a held Evidence batch has one item above one request and one within it
- **THEN** the agent sends each item with the block and its own `send` values, and both held files reach their saves

#### Scenario: A batch item above the per-file cap

- **WHEN** one batch item is above `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`
- **THEN** the batch is refused with the per-file cap's wording and no ticket is issued

### Requirement: A session accepts a save-bound ticket

On a personal server `POST /upload/sessions` SHALL accept every ticket the upload tools issue, with any `Upload-Length` up to the session cap. It SHALL accept the owner's unrestricted login for any length within the cap. It SHALL accept a login that is not the owner's only for a length within one request's cap. It SHALL check the authority, the session hold quota, the allowance and disk room before it spends the ticket. Each refusal SHALL be typed, say nothing was kept, and leave the ticket usable.

#### Scenario: An opening reply is lost after the session is created

- **GIVEN** a save-bound ticket opened a parts session and its opening reply was lost
- **WHEN** the same ticket opens with the same length and digest while the issuing login remains authorised
- **THEN** the server returns the existing session and its original credentials
- **AND** no second session opens

#### Scenario: A non-owner's small file

- **WHEN** a non-owner's save-bound ticket opens a session for a length within one request's cap
- **THEN** the session opens, the file arrives and the save commits under that login's own authority

#### Scenario: A non-owner's large file

- **WHEN** a non-owner's save-bound ticket opens a session for a length above one request's cap
- **THEN** the session is refused with a typed reason before the ticket is spent, and the ticket still opens a session for a file within the cap

#### Scenario: The hold quota refuses at open

- **WHEN** a session's length would pass the login's session hold quota
- **THEN** the open is refused before the ticket is spent, and the ticket still works

### Requirement: The session's state rides in a response header

A session's GET and HEAD answers SHALL carry its state in the `Exomem-Upload-State` header. A bound session's committed read SHALL answer the arrival save's verdict in that header as the upload's status names it: `saved`, `held`, `kept` or `unknown`. A held, kept or uncertain save SHALL never read `failed`. The block SHALL read the state from the header and SHALL print the reply's `outcome`. When the state is not `saved`, or the outcome is unreadable, the block SHALL print the outcome if it reads one and SHALL exit non-zero.

#### Scenario: A bound session's committed read answers the save's verdict

- **WHEN** the block polls a committed session whose arrival save ran
- **THEN** the header answers the save's verdict, and the block exits on it

#### Scenario: A parts save that did not commit

- **WHEN** a parts send's arrival save is refused or its outcome is uncertain
- **THEN** the header reads `held` or `unknown`, never `failed`, and the block prints the save's sentence and exits non-zero

#### Scenario: An expired parts session has a kept save

- **WHEN** the server keeps a parked save's file in intake
- **THEN** its upload status reads `waiting` with the retry step while the parts session lives
- **AND** if the parts session expires with the file still kept, the upload status reads `kept` and names the kept save
- **AND** a discarded file has no kept reference in the upload status

#### Scenario: A saved parts read has no readable outcome

- **WHEN** a session read carries `saved` and its outcome is unreadable
- **THEN** the block prints "Whether it was saved is not known yet." and exits non-zero, and the agent reads `uploads.status`

### Requirement: The send's HTTP status is its exit signal

A save-bound send SHALL return JSON with `outcome` first. It SHALL use 201 for a saved or reused file, 202 for a refused or uncertain save after accepting bytes, and 4xx or 5xx for a refused send that kept nothing. The block SHALL read the session's final answer and its `Exomem-Upload-State` header on a personal server and on a Cloud cell. The block SHALL exit 0 only when the state reads saved and the body carries a readable `outcome`.

#### Scenario: A committed save

- **WHEN** an arrival save commits
- **THEN** the answer is 201 with a JSON body whose `outcome` says it was saved, and the block exits 0
- **AND** the block prints that sentence and no hash, size or warning

#### Scenario: A file an earlier save keeps

- **WHEN** an arrival save finds the file's exact bytes already saved
- **THEN** the answer is 201 with a JSON body whose `outcome` says the file was already saved, and the block exits 0

#### Scenario: A refused save keeps the bytes

- **WHEN** an arrival save is refused after the bytes are held
- **THEN** the answer is 202 with the refusal's `outcome`, and the block prints it and exits non-zero

#### Scenario: A 201 has no readable outcome

- **WHEN** the block cannot read an outcome from a 201 answer
- **THEN** it prints "Whether it was saved is not known yet." and exits non-zero

### Requirement: The send's reply leads with one plain outcome sentence

The block SHALL run silent, with no progress meter and no raw HTTP. The send's reply SHALL lead with one plain outcome sentence. Ticket, hash, parts, resume and status details SHALL sit in a clearly marked diagnostics part below it.

#### Scenario: The outcome sentence says nothing technical

- **WHEN** the send's reply reports the outcome
- **THEN** its leading sentence holds no hash, ticket, status name or part count
- **AND** those details sit in a marked diagnostics part below it

### Requirement: A spent ticket's refusal says the file may have been saved

A send refused on a spent or expired save-bound ticket SHALL answer "This upload was already used or has expired; it may have been saved." and mark `handoff_spent`, naming no `upload_files` remedy. The block SHALL print that sentence and exit non-zero. The call's reply SHALL carry the `status` name in its diagnostics, so the agent can read it. A refused ticket with no live status record SHALL never say that it may have been saved.

#### Scenario: A rerun after the first send committed

- **WHEN** the block reruns a send whose ticket was already spent and holds no record
- **THEN** the refusal says the upload was already used or has expired and may have been saved, and names no `upload_files` remedy

#### Scenario: A ticket this server never issued

- **WHEN** a send carries a well-formed ticket that this server never issued
- **THEN** the refusal says "Not sent: this upload was never valid here, or it was already used; ask for a new upload." and never that it may have been saved

### Requirement: Only the gateway's terminal refusal ends a kept Cloud upload

The block SHALL discard its kept record and open no session only when the gateway's own `Exomem-Upload-Refusal` names `UPLOAD_SESSION_AUTHORITY_ENDED` on a 401, or `UPLOAD_SESSION_GONE` on a 404 or 410. The gateway SHALL NOT relay that header from a cell. On any other answer the block SHALL keep its record and send no create.

#### Scenario: A bare 401 or 404 from the gateway

- **WHEN** a Cloud rerun's check of its kept session gets 401 or 404 without the header
- **THEN** the block keeps its record, sends no create, prints "Whether it was saved is not known yet." and exits non-zero

#### Scenario: A session the cell no longer has

- **WHEN** a Cloud rerun's check gets 404 with `Exomem-Upload-Refusal: UPLOAD_SESSION_GONE`
- **THEN** the block discards its record, sends no create and prints the gateway's `outcome`, which says that the file may have been saved and to save again if it was not

#### Scenario: A refusal that a rerun cannot change

- **WHEN** the block's check of its kept session gets a status that HTTP does not define as "try later", such as 403
- **THEN** the block keeps its record, sends no create and prints the body's `outcome`

#### Scenario: A cell without session routes

- **WHEN** a cell whose session routes are off answers a session's `HEAD` with 404
- **THEN** the gateway sends no `Exomem-Upload-Refusal`, and the block keeps its record

#### Scenario: A cell that sends the header

- **WHEN** a cell's answer carries `Exomem-Upload-Refusal`
- **THEN** the gateway does not relay that header

#### Scenario: A personal server

- **WHEN** the block's check of its kept personal session gets 401
- **THEN** it keeps its record, and on 404 or 410 it discards the record

## REMOVED Requirements

### Requirement: Evermatter serves the sender the line runs

**Reason**: Both directory reviews refuse a server that returns script text the agent runs. The packaged block replaces the sender, so nothing fetches it.
**Migration**: "One packaged block sends every upload" holds the client. "The served sender is gone" holds the retirement. "The block's own exits print one plain sentence" holds the sentences for a missing `curl` and a missing hash tool.

### Requirement: The client applies its shell permission policy

**Reason**: It named `send.shell`, which no reply carries now.
**Migration**: "The agent runs the packaged block under its client's shell policy" keeps the rule for the block.

### Requirement: The sender measures the file and picks its route

**Reason**: One path serves every size, so no route is picked.
**Migration**: "One packaged block sends every upload" and "Every upload ticket opens a session" hold the behaviour. A file above the session cap is refused at create with the per-file cap's wording.

### Requirement: An over-cap upload sends in parts that resume

**Reason**: Every upload sends in parts now, not only an over-cap file.
**Migration**: "One packaged block sends every upload" holds the digest, the record, the resume and the changed-file case.

### Requirement: One run of an upload at a time

**Reason**: The lock folder and its stale-lock takeover do not fit the block's budget, and the server's offset check already serializes a session.
**Migration**: "Two runs of one upload do not corrupt it" holds the rule.

### Requirement: The sender's own exits print a plain sentence

**Reason**: It named the sender, and the Cloud line's sentence table moves to the gateway.
**Migration**: "The block's own exits print one plain sentence" holds the block's exits. "The gateway answers its own upload refusals with an outcome" holds the gateway's sentences.

### Requirement: A Cloud cell keeps one inline one-request line

**Reason**: The inline line is a second client that a server returns as text. A cell with sessions off now refuses at issue.
**Migration**: "A cell with sessions off refuses upload at issue" holds the refusal. The cell's cap on a one-request send stays on the `/upload` route.

### Requirement: The Cloud line names the gateway's own answers

**Reason**: The line held the sentence table. The gateway's bodies hold it now.
**Migration**: "The gateway answers its own upload refusals with an outcome" holds the sentences.

### Requirement: A Cloud session cell serves the sender line

**Reason**: The sender and its line are retired.
**Migration**: "One packaged block sends every upload" holds the client, and its rerun after a ticket's expiry keeps the behaviour that the kept sender gave.

### Requirement: Every personal upload lane sends a large file in parts

**Reason**: Its `next` steps were shell lines. Every ticket opens a session now, whatever the size.
**Migration**: "Every upload ticket opens a session" holds the lanes and their scenarios.
