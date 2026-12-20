## MODIFIED Requirements

### Requirement: The hook renders the capture scopes
When the packet carries a `capture_scopes` block, the hook SHALL render it right after the capture policy, within a bound not below the server's, and omit it whole when it is over that bound. Its header SHALL say that the owner set each value and that the names are registry keys or memory references. The block SHALL count in the hook's total context cap and SHALL NOT take room from the working-set render's own budget or the policy.

#### Scenario: The hook renders the lowered subjects
- **WHEN** the packet carries a capture policy and a `capture_scopes` block
- **THEN** the injected context carries the policy, then the scopes, in that order, and the working set follows

#### Scenario: An over-long list is left out whole
- **WHEN** `capture_scopes` is longer than its bound
- **THEN** the hook renders the policy and no part of the scopes

#### Scenario: The header names memory references
- **WHEN** the block names a collection by its memory reference
- **THEN** the injected header says that the names are registry keys or memory references
