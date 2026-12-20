# retry-safe-mutations Specification

## Purpose
Make MCP mutation retries safe: a successful mutation repeated by the same authenticated principal with the same command and canonical arguments is replayed rather than re-executed, within a narrow bounded window. Failed mutations stay retryable, and explicit idempotency keys remain authoritative for REST and CLI.

## Requirements

### Requirement: Prompt MCP retries replay successful mutations
The system SHALL detect a successful mutation repeated through MCP by the same authenticated principal with the same command and canonical arguments within a bounded retry window. It SHALL resolve the completed write without executing the mutation leaf again. Replay SHALL resolve the persisted terminal even when the original call's derived-state acknowledgement failed after the commit.

The compact and full projections of a replayed terminal SHALL carry `replayed: true`. When a replay returns the stored terminal, it SHALL retain the stored `mutated`, `request_id` and `receipt_id`. A verified no-op replay terminal SHALL report `status="replayed"` and `mutated=false` and retain original identities when available. A committed terminal recovered from exact canonical receipt evidence SHALL retain the available commit fields. Receipt-only recovery SHALL use an empty leaf when the receipt holds no leaf content. An original terminal SHALL omit the replay marker. Legacy detail for a versioned terminal SHALL return the compatibility leaf without adding the terminal's replay marker. Pre-versioned results remain replayable under the mutation-terminal contract.

#### Scenario: Lost save acknowledgement is retried
- **WHEN** an authenticated MCP client repeats an identical successful additive save within the retry window using compact or full detail
- **THEN** the system resolves the completed save and creates only one vault artifact
- **AND** the projection carries `replayed: true` and full detail provides the original receipt identity when available

#### Scenario: Lost delete acknowledgement is retried
- **WHEN** an authenticated MCP client repeats an identical successful delete within the retry window
- **THEN** the system resolves the completed delete without executing the mutation leaf again

#### Scenario: Artifact batch acknowledgement failed after commit
- **WHEN** an artifact preservation commits, its derived-state acknowledgement fails, and the client repeats the identical call within the retry window
- **THEN** the system resolves the persisted batch terminal as a success
- **AND** full detail exposes `derived_sync="pending"` in `diagnostics.operational`
- **AND** no file is fetched or written again

#### Scenario: A verified no-op supplies a replay terminal
- **WHEN** the system verifies that a governed write is a no-op replay
- **THEN** the terminal records `status="replayed"`, `mutated=false`, `replayed: true` and the original identities available for the commit
- **AND** compact and full show the marker and full detail shows the operational fields in `diagnostics.operational`

#### Scenario: A canonical receipt recovers a committed terminal
- **WHEN** a retry recovers a missing terminal from exact canonical receipt evidence of a successful commit
- **THEN** full detail shows `status="committed"` and `mutated=true` in `diagnostics.operational`
- **AND** the system does not execute the mutation leaf again

#### Scenario: A client requests legacy detail for a replayed terminal
- **WHEN** the client retries a completed versioned mutation with `response_detail="legacy"`
- **THEN** the system returns the compatibility leaf without adding the terminal's replay marker
- **AND** the mutation leaf does not execute again

### Requirement: Implicit retry detection is narrowly scoped and bounded
The system MUST scope implicit retry detection to the authenticated caller when available, MUST compare canonical command arguments, and MUST expire implicit completed entries after 600 seconds. Canonical arguments SHALL be the schema-validated arguments with defaults applied, with every string in Unicode NFC and with sorted keys, so one text composed in two ways is one request. The digest SHALL NOT depend on vault state. Calls from another authenticated principal or after the window SHALL execute normally.

#### Scenario: Different principals submit identical mutations
- **WHEN** two authenticated principals submit the same command and arguments within 600 seconds
- **THEN** neither principal's call suppresses the other's mutation

#### Scenario: Intentional later repetition
- **WHEN** the same principal repeats identical mutation arguments after 600 seconds
- **THEN** the mutation leaf executes again

#### Scenario: The same text in another Unicode composition
- **WHEN** an authenticated MCP client repeats a successful write whose text differs only in Unicode composition (a precomposed letter and a base letter with a combining mark)
- **THEN** the system replays the first result and executes the mutation leaf once

### Requirement: Failed mutations remain retryable
The system SHALL NOT cache a failed mutation as a successful replay result and SHALL remove its pending implicit entry so a later identical call can execute.

#### Scenario: First attempt fails before completion
- **WHEN** an implicitly keyed MCP mutation raises an error and the client retries it
- **THEN** the retry executes the mutation leaf instead of replaying the error

### Requirement: Explicit idempotency remains authoritative across surfaces
The system SHALL preserve caller-supplied idempotency keys and mismatch rejection for REST and CLI callers, and SHALL accept explicit keys at the MCP adapter for mutation-capable tools. MCP explicit keys MUST use verified normalized principal identity, never raw bearer or session fallback. Existing vault and verified client isolation, credential-issuance replay exclusions and retention SHALL remain effective whether or not writer-lease coordination is enabled.

#### Scenario: Standalone REST retry with explicit key
- **WHEN** a standalone deployment receives two identical mutations with the same explicit idempotency key
- **THEN** it executes the mutation once and replays the saved result

#### Scenario: Explicit key reused with different input
- **WHEN** a caller reuses an explicit idempotency key for different canonical arguments
- **THEN** the system rejects the call with `IDEMPOTENCY_KEY_REUSED`

#### Scenario: MCP caller loses a mutation response
- **WHEN** an authenticated MCP caller repeats a mutation with the same explicit key within retention
- **THEN** the persisted result returns without another mutation
- **AND** the caller supplies the key through `tools/call` metadata under `io.exomem/idempotency_key`

#### Scenario: Another verified principal uses the same key
- **WHEN** another principal submits the same explicit key and arguments
- **THEN** that principal cannot replay the first principal's result

#### Scenario: MCP caller omits the explicit key
- **WHEN** an MCP mutation omits the explicit key
- **THEN** existing implicit replay behavior remains unchanged

### Requirement: Interrupted import applies reconcile under their original identity

The service SHALL admit reconciliation only for an exact interrupted import apply identity, or for the identity of a `file` call whose attempt held an apply invocation. It SHALL preserve vault, verified-client and principal isolation, reject changed command arguments and serialize recovery under the normal writer guard. A complete terminal SHALL replay normally. Partial import custody SHALL NOT become a whole-call commit receipt. A reconciling `file` call SHALL repeat only the apply that its identity stored, or run no apply when the attempt stored none. That repeated apply MAY finish its own remaining chunks, because each source it files is filed once; the call SHALL run no other apply. Unknown outcomes for other mutations SHALL remain blocked.

#### Scenario: An exact import retry meets a retained unknown outcome

- **WHEN** a proven-abandoned import apply has a retained unknown outcome and the same caller repeats the exact mutation
- **THEN** one owned attempt reconciles its durable import checkpoint and returns truthful progress or an explicit unresolved boundary
- **AND** concurrent retries cannot import the same item twice

#### Scenario: An exact file retry meets a retained unknown outcome

- **WHEN** a `file` call is cut after its apply committed a chunk and the same caller repeats the exact call
- **THEN** one owned attempt repeats that apply, which may finish that apply's remaining chunks, files each source once and reports the committed work
- **AND** the call runs no other apply

#### Scenario: A caller changes the command under an explicit key

- **WHEN** an import caller reuses an explicit key with changed canonical apply arguments
- **THEN** the service rejects the mismatch without importing another item

#### Scenario: An unrelated mutation has an unknown outcome

- **WHEN** a non-import mutation with an unknown outcome receives an identical retry
- **THEN** the existing fail-closed outcome remains unchanged
