## MODIFIED Requirements

### Requirement: MCP authorization admits an exact-byte upload handoff

`transfer_artifact` SHALL accept upload with `hold=true`, a destination lane and `expected_sha256`.
It SHALL issue a single-use capability bound to the current authorized client and login generation, deployment, vault and lane.
Issuance SHALL NOT commit a Source. Upload SHALL revalidate authority before receiving bytes.

#### Scenario: A managed HTTP agent uploads without a local credential

- **WHEN** an authenticated HTTP MCP client prepares a Source upload and consumes it with `exomem attach --handoff-file`
- **THEN** the CLI sends the file bytes through that capability without reading another credential
- **AND** the response supplies a held file handle redeemable by the login that asked for the handoff
- **AND** `capture_source` preserves the original bytes through the existing artifact writer

#### Scenario: An upload capability cannot expand authority

- **WHEN** a capability expires, is replayed, has revoked authority, or names another lane
- **THEN** the service refuses it before admitting uploaded bytes
- **AND** another login cannot redeem the resulting held handle
