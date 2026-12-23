## MODIFIED Requirements

### Requirement: Committed Mutations Persist One Canonical Terminal
The system SHALL construct a versioned canonical terminal record after the canonical writer commits and before the idempotency receipt is marked completed. The terminal MUST contain `ok=true`, `status="committed"`, `mutated=true`, the original request identity, stable receipt identity when available, primary path/paths, and `warnings_count`, plus the complete leaf result retained for projection. The terminal SHALL be persisted before any derived-state acknowledgement (index upsert, graph refresh, advisory projection) runs for the commit. When that acknowledgement fails or exceeds its budget, the persisted terminal SHALL remain a success terminal whose `derived_sync` reads `"pending"` and whose warnings name the component class without a path; the failure MUST NOT be reported as a committed-uncertain error.

#### Scenario: Acknowledgement is lost after terminal persistence
- **WHEN** a mutation commits and deterministic fault injection interrupts delivery after the terminal is persisted
- **THEN** retrying the same identity returns the original terminal without executing the leaf again
- **AND** only one canonical write exists

#### Scenario: Retry uses a different response detail
- **WHEN** one committed identity is requested first as compact and then as full or legacy detail
- **THEN** every request resolves the same persisted terminal and original request identity
- **AND** response presentation is excluded from the mutation payload digest

#### Scenario: Derived acknowledgement fails after the commit
- **WHEN** a mutation commits and deterministic fault injection makes the derived-state acknowledgement raise or exceed its budget
- **THEN** the call returns a success terminal with `status="committed"`, `derived_sync="pending"` and a warning naming the failed component class
- **AND** the terminal is already persisted, so a same-identity retry replays it without executing the leaf again

#### Scenario: A removal replaced the text of a stored terminal

- **GIVEN** a stored terminal whose text held words that statement removal replaced
- **WHEN** the same request is sent again
- **THEN** the replay returns that terminal with the replaced text and writes nothing
