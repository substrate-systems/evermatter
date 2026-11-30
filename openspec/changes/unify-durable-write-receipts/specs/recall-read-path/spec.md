## ADDED Requirements

### Requirement: Reads identify the caller's accepted writes

Recall, search, and direct reads SHALL disclose bounded references to the caller's own relevant accepted writes separately from canonical results. The disclosure SHALL recheck current authority and omit failed writes. If pending information is unavailable, the response SHALL keep that state distinct from an empty result. Canonical bytes become searchable through the ordinary committed-write overlay.

#### Scenario: The caller reads an accepted edit

- **WHEN** a caller has an accepted edit that has not committed and asks for its target
- **THEN** the read returns the available canonical bytes and a separate accepted reference
- **AND** recall and search can identify the accepted reference without using its proposed content as evidence

#### Scenario: The requester lacks the caller binding

- **WHEN** a different account or an unverified session reads the same target
- **THEN** the response does not disclose the accepted reference, arguments, or existence of the write

#### Scenario: An accepted write settles

- **WHEN** an accepted write commits or fails
- **THEN** its accepted reference leaves the pending read disclosure
- **AND** when the commit is proven, normal read-after-write visibility serves the committed bytes

### Requirement: Stateless reads require a caller-supplied reference

A request without a verified conversation binding SHALL use the optional `pending_write_refs` input to identify the accepted writes it wants to see. Omission SHALL give canonical results without pending metadata. Each supplied reference SHALL pass the same current account, client, and originating login checks as receipt lookup.

#### Scenario: A stateless client reads a pending creation

- **WHEN** the originating account and client provide the accepted reference for their creation
- **AND** the canonical page does not yet exist
- **THEN** recall, search, or a direct read can show that accepted reference separately from canonical results
- **AND** another conversation using the same login sees no unsolicited pending reference
