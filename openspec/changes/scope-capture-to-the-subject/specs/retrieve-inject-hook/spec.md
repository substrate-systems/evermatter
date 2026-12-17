## ADDED Requirements

### Requirement: The hook renders the capture scopes
When the packet carries a `capture_scopes` block, the hook SHALL render it right after the capture policy, within its own bound of 600 characters, and SHALL omit it whole when it is over that bound. The bound SHALL NOT take room from the working-set render or from the policy, and the block SHALL count inside the hook's total context cap.

#### Scenario: The hook renders the lowered subjects
- **WHEN** the block carries a capture policy and a `capture_scopes` block
- **THEN** the injected context carries all three in that order

#### Scenario: An over-long list is left out whole
- **WHEN** `capture_scopes` is longer than its bound
- **THEN** the hook renders the policy and no part of the scopes
