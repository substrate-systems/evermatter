## ADDED Requirements

### Requirement: upload_files routes file handles

`upload_files` SHALL accept `files`, one to eight file handles, declared as OpenAI file parameters. With lane `evidence`, `scope` and `category`, it SHALL save the files through the same route and with the same receipt as `save_evidence` with those arguments. Every other call with `files` SHALL be refused before any fetch with `UPLOAD_FILES_USE_SAVE`, and its outcome SHALL name `save_source` with a title or `save_evidence` with `scope` and `category`, each with the same `files`.

#### Scenario: Evidence attachments save in one call

- **WHEN** an agent calls `upload_files(lane="evidence", scope, category, files=[handle])`
- **THEN** the file is stored under `Evidence/<scope>/<category>/` and the reply carries the same receipt as `save_evidence` with those arguments

#### Scenario: A Source attachment is sent to save_source

- **WHEN** an agent calls `upload_files(lane="source", files=[handle])`
- **THEN** nothing is fetched or stored, and the refusal names `save_source` with a title and the same `files`

### Requirement: files excludes the ticket arguments

`upload_files` SHALL refuse `files` together with `expected_sha256`, `size_bytes`, `import_identity`, `hold` or lane `import`, and the refusal SHALL name the field.

#### Scenario: files with a digest

- **WHEN** an agent calls `upload_files(lane="source", files=[handle], expected_sha256=…)`
- **THEN** the refusal names `expected_sha256` and nothing is fetched

### Requirement: A Cloud cell refuses upload_files with files

A Cloud cell SHALL refuse every `upload_files` call with `files` before any fetch with `UPLOAD_FILES_USE_SAVE`, and SHALL NOT report a transport failure.

#### Scenario: Cloud names the commands that fetch

- **WHEN** an agent calls `upload_files(lane="evidence", scope, category, files=[handle])` on a Cloud cell
- **THEN** the refusal names `save_evidence` with the same arguments, and no fetch is attempted

### Requirement: The handoff says who failed

The reply to `upload_files` without `files` SHALL, in this order, tell an agent holding the file as an attachment to pass it in `files` of `save_source` or `save_evidence`, give the send step, and, where a page step exists, tell a client with no shell or no network to give the person the page link. It SHALL state that the call reached Evermatter, so a failed name lookup from the client's sandbox does not show an outage, and that a timeout is unknown. The text SHALL name no client.

#### Scenario: A Source ticket names the attachment route

- **WHEN** an agent calls `upload_files(lane="source", expected_sha256=…)`
- **THEN** the reply's outcome says the file is not kept yet, and its first step names `files` of `save_source`

### Requirement: upload_files refusals name the field

`upload_files` SHALL refuse each argument that the chosen lane does not accept by naming that argument and the change that fixes it.

#### Scenario: A stray description on a Source upload

- **WHEN** an agent calls `upload_files(lane="source", description="x")`
- **THEN** the refusal names `description` and says to remove it for lane source

### Requirement: A busy file capture says what it proves

When `save_source` or `save_evidence` with `files` is refused with `COLLECTION_STORE_BUSY` and `committed: false`, the refusal SHALL say that nothing was saved and that the same files can be sent again. Without `committed: false`, it SHALL say only that kept files come back `already_stored` on a resend.

#### Scenario: A proven-empty busy refusal

- **WHEN** `save_source` with `files` is refused with `COLLECTION_STORE_BUSY` and `committed: false`
- **THEN** the refusal says nothing was saved and the same files can be sent again

### Requirement: A page ticket names its status

A destination ticket's reply on a personal server SHALL carry a `status` name that cannot redeem the ticket, and the server SHALL keep its record apart from the ticket until the ticket's expiry plus the hold TTL.

#### Scenario: Reading status does not revive the ticket

- **WHEN** a ticket has been claimed and its status read
- **THEN** a second send with that ticket is refused as spent

### Requirement: uploads.status reads a page ticket's record

`inspect_memory` operation `uploads.status` SHALL report, for the session that the ticket binds, one of `not_received`, `arriving`, `refused` with its code, `held` with the held `file`, or `saved` with the stored receipt. Any other session, and an unknown or expired name, SHALL get one identical not-found answer.

#### Scenario: The agent sees the person's send land

- **WHEN** an agent issues a destination ticket, gives the person the page link, and the person sends the file
- **THEN** `uploads.status` reports `not_received` before the send and `saved` with the stored receipt after it

#### Scenario: Another session learns nothing

- **WHEN** a different session asks `uploads.status` for that name
- **THEN** the answer is identical to the answer for an unknown name

### Requirement: The download handoff says who opens it

The reply to `download_files` SHALL lead with an outcome chosen by the delivery it carries:
- with an HTTPS delivery, give the person the link to open on their own device;
- on a Cloud cell, run the reply's `next_step` on a computer with the command-line client and network;
- with only an MCP resource, read the resource.

#### Scenario: A personal server hands over a photo

- **WHEN** an agent calls `download_files` for a stored photo on a personal server with an HTTPS base URL
- **THEN** the reply's outcome tells it to give the person the link

#### Scenario: A Cloud cell hands over a photo

- **WHEN** an agent calls `download_files` for a stored photo on a Cloud cell
- **THEN** the reply's outcome names its `next_step` command and offers no link

### Requirement: The download outcome carries the proof and says who failed

The `download_files` outcome SHALL give each original's size and SHA-256 for comparison, and SHALL state that the call reached Evermatter, so a failed name lookup from the client's sandbox does not show an outage. The text SHALL name no client.

#### Scenario: The agent can check the bytes

- **WHEN** an agent calls `download_files` for a stored photo
- **THEN** the outcome carries the original's size and SHA-256 and the no-outage line

### Requirement: A partly failed download batch shows its refusals

When some pages in a `download_files` call are refused, the outcome SHALL count the ready and refused pages and name each refused page.

#### Scenario: One of two pages is refused

- **WHEN** an agent asks for two pages and one cannot be prepared
- **THEN** the outcome says one is ready and one was refused, and names the refused page
