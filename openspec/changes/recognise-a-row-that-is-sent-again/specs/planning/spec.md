## MODIFIED Requirements

### Requirement: Stable Planning refusal envelope
The Python Planning leaf SHALL raise the existing internal `OpError` with `code`, `message`, and `remediation`; it SHALL NOT return an error-shaped success result. For every Planning-specific refusal, `message` and `remediation` SHALL each be non-empty, non-sensitive text of at most 512 UTF-8 bytes. Unexpected exceptions SHALL remain native MCP errors or the existing internal-error handling for the other facades rather than being mislabeled as Planning refusals.

#### Scenario: Hidden target does not change relation refusal
- **WHEN** an area or parent reference names a withheld rather than nonexistent target
- **THEN** the same bounded `INVALID_PLAN_RELATION` application envelope is returned without target identity or existence

#### Scenario: Deliberate refusal has surface parity
- **WHEN** the same Planning-specific validation refusal is invoked through MCP, REST, CLI `--json`, and human CLI
- **THEN** MCP, REST, and JSON CLI expose the same `{success: false, error: {code, message, remediation}}` data while human CLI renders the same three fields and canonical operation-error exit status

#### Scenario: Unexpected exception stays outside the application-error plane
- **WHEN** an unexpected implementation exception escapes the Planning leaf
- **THEN** the MCP wrapper preserves native execution-error behavior and no facade converts it into a Planning-specific stable code

## ADDED Requirements

### Requirement: Planning refusal on every surface
The generated MCP wrapper SHALL project a deliberate Planning operation error as normal tool content rather than a native MCP execution error, with exactly `{success: false, error: {code, message, remediation}}` and the row data that "Planning refusal of a readable item" allows. REST and CLI `--json` SHALL return the same exact envelope and stable code; human CLI SHALL render `Error [<code>]: <message>`, then the remediation, and use the canonical operation-error exit status.

#### Scenario: A refusal without row data
- **WHEN** a Planning call is refused for an invalid argument
- **THEN** the MCP, REST and CLI `--json` envelopes hold only `code`, `message` and `remediation` in `error`

### Requirement: Stable Planning refusal codes
Planning-specific stable codes SHALL include `INVALID_PLAN_ARGUMENTS`, `PLANNING_PROFILE_REQUIRED`, `INVALID_PLAN`, `PLAN_NOT_FOUND`, `AMBIGUOUS_PLAN`, `PLAN_ID_CONFLICT`, `STALE_PLAN_CONTAINER`, `STALE_PLAN_ITEM`, `INVALID_PLAN_RELATION`, `INVALID_PLAN_CONTINUATION`, `STALE_PLAN_SNAPSHOT`, and `PLAN_RESPONSE_TOO_LARGE`; each SHALL have one deterministic default remediation in the shared error registry.

#### Scenario: Each code has a remediation
- **WHEN** a Planning-specific refusal gives no remediation of its own
- **THEN** the shared error registry supplies the one that belongs to its code

### Requirement: Other errors keep their metadata in Planning
Existing shared collection, governance, create-only, writer-busy, and committed-terminal errors SHALL retain their existing public fields and retry or commit metadata unchanged when a Planning call raises them.

#### Scenario: A busy writer
- **WHEN** a Planning mutation meets a busy writer
- **THEN** the refusal keeps the retry metadata of the shared writer-busy error

### Requirement: Planning refusal of an unseen target
Missing and withheld targets SHALL use the same Planning-specific code, message, and remediation. An ambiguous refusal SHALL contain no current item values, title, body, relationship, or hash.

#### Scenario: A withheld item reads as a missing one
- **WHEN** a caller names a Planning item that it may not read, or one that does not exist
- **THEN** both refusals have the same code, message and remediation

### Requirement: Planning refusal of a readable item
A refusal of an edit whose id is stale or is the item's permanent key, and of an add whose key an item has, SHALL be able to carry the item's current id and, in `current_values`, what the caller's own query gives for the fields that the save sent. It SHALL carry no other value and never the body. For an item that the caller may not read, it SHALL equal the refusal for a missing item. `current_values` SHALL have a bound of its own beside the bounds of `message` and `remediation`.

#### Scenario: A stale edit shows what the caller may query
- **WHEN** a caller edits a Planning item that it may read by a stale id or by the item's permanent key
- **THEN** the refusal carries the item's current id and its values in the sent fields only, and nothing is written

#### Scenario: A stale edit of a withheld item shows nothing
- **WHEN** a caller edits a Planning item that it may not read by a stale id or by the item's permanent key
- **THEN** the refusal equals the one for an item that does not exist

#### Scenario: An agent-facing tool joins the texts
- **WHEN** an agent-facing tool shows the message and the remediation as one text
- **THEN** that text is at most as long as both bounds together
