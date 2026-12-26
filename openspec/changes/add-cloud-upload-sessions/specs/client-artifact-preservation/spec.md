## ADDED Requirements

### Requirement: A Cloud upload cell sends a large file in parts through its gateway

When `EVERMATTER_CLOUD_UPLOAD_SESSIONS` is on, a Cloud upload cell SHALL serve the resumable session routes and SHALL offer a session in its upload handoff for a file above one request and within `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`. When the switch is absent or off, the cell SHALL serve no session route and offer no session, whatever the cap.

#### Scenario: An agent sends a large file to Cloud and loses the connection

- **WHEN** an agent runs the served shell lines for a 1 GiB file against Cloud and the connection drops once
- **THEN** the lines resume from the offset the gateway relays
- **AND** the saved receipt names the SHA-256 of the whole file

#### Scenario: The commit runs after the last request ended

- **WHEN** a session's commit runs in the background after its last part's request has ended
- **THEN** the cell checks the stored binding and governance without request context
- **AND** the commit completes

#### Scenario: Sessions switched off

- **WHEN** the cell's session switch is absent or off
- **THEN** a handoff for a file above one request is refused with `TOO_LARGE`, without advice to change a server setting, and no session route answers

### Requirement: The gateway binds every Cloud session request to its session

Session creation SHALL carry the gateway's origin proof of purpose `upload` bound to the resumable ticket. Every later session request SHALL carry a proof of purpose `upload-session` bound to that session's id, and the cell SHALL refuse a request without it before reading its body.

#### Scenario: A part without the session's proof

- **WHEN** a request reaches a cell's session route without a valid `upload-session` proof for that session's id
- **THEN** the cell refuses it before reading the body

### Requirement: The Cloud session secret joins the gateway's capsule and the cell's secret

The gateway SHALL return the session secret as its signed session capsule and the cell's secret joined by a colon, and SHALL forward only the cell's secret. It SHALL relay the cell's relative `Location` unchanged, and read each upload header under its `Exomem-` and `Evermatter-` spellings. Paths, headers, envelopes, proof fields and the capsule SHALL match `infra/contracts/cloud-upload-sessions-v1.json`.

#### Scenario: A session request for another session

- **WHEN** a request carries a valid capsule for one session and names another session's path
- **THEN** the gateway refuses it without contacting the cell

### Requirement: A Cloud session needs room for its commit

Before a resumable ticket is spent, a Cloud cell SHALL require room for the commit's peak. With an upload floor, the commit's reserve function computes it. Without one, the parts and the commit's copies, at least a save's two copies for a held session, SHALL fit in the volume's free bytes less other open sessions' unsent bytes, and a refusal SHALL say nothing was kept and name the largest file the cell can take.

#### Scenario: A file larger than the cell's room

- **WHEN** an agent opens a session on a cell without an upload floor, and its parts and the copies of its commit or save need more room than the cell has beside other open sessions' unsent bytes
- **THEN** the open is refused before the ticket is spent and before any byte moves
- **AND** the refusal names the largest file the cell can take now, and the ticket stays usable

#### Scenario: The same save after a stranded send

- **WHEN** a Cloud session for the same login, file digest and target is still receiving and the same save opens a new one
- **THEN** the cell retires the older session and counts its room as free before it checks room for the new one

### Requirement: A cell keeps the broker's cap for pulls

Hosted and Cloud cells SHALL keep the per-file and per-call cap that the artifact broker's grants carry, and fixed deadlines, for every pull through the broker. A Cloud cell with upload sessions on SHALL redeem a held file handle up to the session maximum, because its bytes are already on the cell. A call that carries an adoption key SHALL keep that cell cap on every server, with the server's own deadlines, because replaying it re-verifies the stored artifact in memory.

#### Scenario: Held Evidence above 100 MiB on Cloud
- **WHEN** an agent saves Evidence from a 500 MiB file held through a Cloud session
- **THEN** the save keeps the file by its exact bytes

### Requirement: A Cloud session cell serves the sender line

On a Cloud upload cell that serves sessions, a save's `upload` reply SHALL serve the sender line. The cell SHALL serve the sender only with the gateway's `upload-sender` proof and no ticket, and its create SHALL admit a save-bound ticket. The sender's Cloud form SHALL read `Exomem-Upload-State`. A rerun SHALL run kept sender bytes only after they match the pinned digest (design D8).

#### Scenario: A saved Cloud send

- **WHEN** the sender sends a file through a gateway that relays only the contract's headers, and the cell saves it
- **THEN** the line's first line is the saved sentence and it exits 0

#### Scenario: The gateway answers for itself

- **WHEN** the gateway answers 429 or 503 to the sender's send
- **THEN** the line prints "Evermatter Cloud is unavailable. Try again later." and gives the `status` read

#### Scenario: The gateway is busy when the line fetches the sender

- **WHEN** the gateway answers 429 or 503 to the line's fetch of the sender
- **THEN** the line prints "Not kept this time: Evermatter Cloud is unavailable. Try again later." and gives the `status` read, never "Evermatter refused this send"

#### Scenario: A cell refuses the open

- **WHEN** the gateway relays a cell's refusal of the sender's open with a status that HTTP does not define as "try later", such as 403
- **THEN** the line says the upload could not start and prints the refusal's JSON in diagnostics, without saying to run the line again
- **AND** the reply's run instruction tells the agent to use the reason in that JSON's `outcome`

#### Scenario: A fetch spends nothing

- **WHEN** the gateway relays `GET /upload/sessions/sender` for an unspent ticket
- **THEN** the cell answers the sender without a ticket, and the ticket stays unspent for the send that follows

#### Scenario: A rerun after the handoff expired

- **WHEN** a send in parts is cut after some parts arrived, the handoff's 900 seconds pass so that a new sender fetch is refused, and the agent runs the same line again
- **THEN** the line runs the kept sender after its digest matches, makes no second create, and resumes the session from the cell's offset

#### Scenario: A kept sender that changed

- **WHEN** the sender kept in the upload directory no longer matches the pinned digest
- **THEN** the line does not run it, fetches the sender again with the ticket, and keeps the session's files if that fetch is refused

### Requirement: Only the gateway's terminal refusal ends a kept Cloud upload

A Cloud client SHALL discard its kept files and open no session only when the gateway's own `Exomem-Upload-Refusal` names `UPLOAD_SESSION_AUTHORITY_ENDED` on a 401, or `UPLOAD_SESSION_GONE` on a 404 or 410. The gateway SHALL NOT relay that header from a cell. On any other answer the client SHALL keep its files and send no create (design D9).

#### Scenario: A bare 401 or 404 from the gateway

- **WHEN** a Cloud rerun's check of its kept session gets 401 or 404 without the header
- **THEN** the client keeps both kept files, sends no create and says to run the line again
- **AND** the sender also gives the `status` read

#### Scenario: A session the cell no longer has

- **WHEN** a Cloud rerun's check gets 404 with `Exomem-Upload-Refusal: UPLOAD_SESSION_GONE`
- **THEN** the client discards the kept files and sends no create
- **AND** the sender gives the `status` read and says to save again if the file was not saved, and the three-step open line says to ask for a new handoff if the file was not saved

#### Scenario: A refusal that a rerun cannot change

- **WHEN** the Cloud three-step open line's check of its kept session gets a status that HTTP does not define as "try later", such as 403
- **THEN** the line keeps its kept files, sends no create, and names a new handoff run from another directory

#### Scenario: A refusal of the sender's check that a rerun cannot change

- **WHEN** the Cloud sender's check of its kept session gets a status that HTTP does not define as "try later", such as 403
- **THEN** the sender keeps its kept files, sends no create, gives the `status` read and names the same save once more

#### Scenario: A cell without session routes

- **WHEN** a cell whose session routes are off answers a session's `HEAD` with 404
- **THEN** the gateway sends no `Exomem-Upload-Refusal`, and the client keeps its files

#### Scenario: A cell that sends the header

- **WHEN** a cell's answer carries `Exomem-Upload-Refusal`
- **THEN** the gateway does not relay that header

#### Scenario: The personal sender keeps its rule

- **WHEN** the personal sender's check of its kept session gets 401
- **THEN** it keeps its kept files, as before this change

## MODIFIED Requirements

### Requirement: A Cloud cell keeps one inline one-request line

A Cloud `upload` reply from a cell that does not serve sessions SHALL serve one inline line. The line SHALL refuse an over-cap file before sending and name the cap and file size. It SHALL use one request, print a plain verdict, and preserve the gateway body in diagnostics. The run text SHALL say that a rerun sends the whole file. Curl 7.84.0 or later reads the upload verdict header. If the verdict is unreadable, the line SHALL give the status read.

#### Scenario: A measured file over the cell's cap

- **WHEN** the Cloud line measures the file over the cell's cap
- **THEN** it refuses before any byte moves and names the cap and the file's size

### Requirement: A standalone server pulls file handles up to the upload session maximum

On a standalone server, `preserve_artifacts` and `capture_source` SHALL accept a client file handle, and a call's handles together, up to `EXOMEM_UPLOAD_SESSION_MAX_BYTES`, and SHALL hold an upload only up to that cap. A pull SHALL stop with a stable timed-out failure and remove its temporary bytes when no byte arrives within its per-read timeout, or when its average rate falls below the documented minimum after a fixed allowance. Each byte received SHALL extend its file's and call's deadlines.

#### Scenario: A file handle larger than 100 MiB
- **WHEN** a standalone server pulls a client file handle larger than 100 MiB and within the session maximum
- **THEN** it streams the bytes to private temporary storage and preserves them

#### Scenario: A slow but healthy pull
- **WHEN** a pull takes longer than the fixed allowance and its average rate stays above the minimum
- **THEN** the pull completes

#### Scenario: A later file in a call
- **WHEN** one call pulls a long first file and then a second file
- **THEN** the second file starts with the time the first file earned for the call

#### Scenario: A trickling pull
- **WHEN** the bytes of a pull arrive slower than the minimum rate after the fixed allowance
- **THEN** the pull stops with a timed-out failure and its temporary bytes are removed

#### Scenario: A Cloud cell
- **WHEN** a Cloud cell pulls a file handle through the artifact broker
- **THEN** the broker grant's cap and the fixed deadlines apply as before

### Requirement: A resumable Source rechecks its issuing authority until publication

A personal server SHALL recheck the current owner binding and issuing login before session operations and at canonical publication. Refreshing an access token SHALL preserve authority while its login remains active. An unreadable authority SHALL leave an unspent ticket available for retry. On a Cloud cell the gateway SHALL make that recheck on every session request, and a commit after the last request SHALL check the stored binding.

#### Scenario: A transfer stops before the final byte

- **WHEN** an upload stops partway or the listener restarts while the issuing login remains valid
- **THEN** the next valid request receives the durable offset and can send the remaining bytes

#### Scenario: The issuing login closes or loses owner access before publication

- **WHEN** on a personal server the login has closed or the account has lost its owner binding by the final authorization check
- **THEN** the listener refuses session access and does not publish any pending Source

#### Scenario: A Cloud login revoked after its last part

- **WHEN** a Cloud login is revoked after the gateway relayed the session's last part
- **THEN** the gateway refuses every later request for that session
- **AND** the cell's background commit publishes the Source under the stored binding
