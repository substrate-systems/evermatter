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

Before a resumable ticket is spent, a Cloud cell SHALL require room for the commit's peak. With an upload floor, the commit's reserve function computes it. Without one, the parts and the commit's copies, or the redeeming save's two copies for a hold without a destination, SHALL fit in the volume's free bytes less other open sessions' unsent bytes, and a refusal SHALL say nothing was kept and name the largest file the cell can take.

#### Scenario: A file larger than the cell's room

- **WHEN** an agent opens a session on a cell without an upload floor, and its parts and commit, or its parts and redeeming save, need more room than the cell has beside other open sessions' unsent bytes
- **THEN** the open is refused before the ticket is spent and before any byte moves
- **AND** the refusal names the largest file the cell can take now, and the ticket stays usable

### Requirement: A cell keeps the broker's cap for pulls

Hosted and Cloud cells SHALL keep the per-file and per-call cap that the artifact broker's grants carry, and fixed deadlines, for every pull through the broker. A Cloud cell with upload sessions on SHALL redeem a held file handle up to the session maximum, because its bytes are already on the cell. A call that carries an adoption key SHALL keep that cell cap on every server, with the server's own deadlines, because replaying it re-verifies the stored artifact in memory.

#### Scenario: Held Evidence above 100 MiB on Cloud
- **WHEN** an agent saves Evidence from a 500 MiB file held through a Cloud session
- **THEN** the save keeps the file by its exact bytes

## MODIFIED Requirements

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
