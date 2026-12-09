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
- **THEN** a handoff for a file above one request is refused with `TOO_LARGE` and no session route answers

### Requirement: The gateway binds every Cloud session request to its session

Session creation SHALL carry the gateway's origin proof of purpose `upload` bound to the resumable ticket. Every later session request SHALL carry a proof of purpose `upload-session` bound to that session's id, and the cell SHALL refuse a request without it before reading its body.

#### Scenario: A part without the session's proof

- **WHEN** a request reaches a cell's session route without a valid `upload-session` proof for that session's id
- **THEN** the cell refuses it before reading the body

### Requirement: The Cloud session secret joins the gateway's capsule and the cell's secret

The gateway SHALL return the session secret as its signed session capsule and the cell's secret joined by a colon, and SHALL forward only the cell's secret. Paths, headers, envelopes, proof fields and the capsule SHALL match `infra/contracts/cloud-upload-sessions-v1.json`.

#### Scenario: A session request for another session

- **WHEN** a request carries a valid capsule for one session and names another session's path
- **THEN** the gateway refuses it without contacting the cell

### Requirement: A Cloud cell redeems a held file up to the session cap

A Cloud cell SHALL redeem a held file handle up to `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` when sessions are on, because the held bytes are already on the cell. Pulls through the artifact broker SHALL keep the broker's grant cap and fixed deadlines.

#### Scenario: Held Evidence above 100 MiB

- **WHEN** an agent saves Evidence from a 500 MiB file held through a Cloud session
- **THEN** the save keeps the file by its exact bytes

#### Scenario: A broker pull above 100 MiB

- **WHEN** a Cloud cell is asked to pull a client file handle larger than 100 MiB through the artifact broker
- **THEN** the pull is refused with the broker's cap

### Requirement: A Cloud session needs room for its commit

Before a resumable ticket is spent, a Cloud cell SHALL require free room for the commit's peak, computed by the function the commit reserves with. A refusal SHALL say that nothing was kept and name the room the cell has.

#### Scenario: A file larger than the cell's room

- **WHEN** an agent asks to send a file whose commit needs more room than the cell has
- **THEN** the call is refused before any byte moves, and the refusal names the room
