## MODIFIED Requirements

### Requirement: Upload handoffs state their limits and completion

A handoff SHALL return `token`, `upload_url`, `ttl_seconds`, `hold=true`, `lane`, `expected_sha256`, `max_bytes`, `handoff_status=handoff_prepared` and `committed=false`.
The ticket's lifetime SHALL NOT exceed 900 seconds. A one-request handoff's upload cap SHALL NOT exceed 100 MiB; a resumable handoff's cap SHALL be the declared file size, within the session maximum. A smaller deployment cap SHALL apply.
The upload SHALL enforce the byte cap while receiving, including requests without Content-Length.

#### Scenario: Uploading bytes does not claim Source custody

- **WHEN** an upload finishes with matching bytes
- **THEN** it returns a held file handle with the verified SHA-256 and byte count
- **AND** only the later capture receipt proves durable Source custody

#### Scenario: The published tool returns a usable capability

- **WHEN** normal response filtering projects an issued handoff
- **THEN** the client receives its usable opaque token unchanged
- **AND** the implementation retains mandatory response filtering

#### Scenario: Cloud implements the same handoff

- **WHEN** the Cloud gateway implements upload handoffs
- **THEN** it binds the capability to the authenticated tenant, originating authorization and lane
- **AND** it applies the same lifetime, byte cap, hash assertion and completion semantics
- **AND** it exposes no cell filesystem path or unauthenticated cell listener

#### Scenario: Cloud sends a file larger than one request in parts

- **WHEN** a Cloud cell with upload sessions switched on issues a handoff for a file larger than one request and within the session cap
- **THEN** the handoff advertises a resumable session at the gateway's `/upload/sessions`, and the session's `Location` is the cell's relative path
- **AND** the gateway binds every session request to the login, tenant and cell that created it, and rechecks that login on each request
- **AND** the session ends as a personal server's session ends: a held file, a save on arrival or a published Source

## ADDED Requirements

### Requirement: A link has a longer life than its ticket

A link that the handoff gives for the person spends the same upload, and its lifetime SHALL NOT exceed 3,600 seconds. A send that began within that time SHALL end at most 3,600 seconds after it began. The link SHALL have the upload cap of the ticket.

#### Scenario: The link outlives the ticket

- **WHEN** twenty minutes have passed since a handoff with a link was issued, and no file came
- **THEN** the ticket takes no file, and the link still takes one
