## ADDED Requirements

### Requirement: A cell move keeps one active mapping

While a re-key or a leave of the tenant lock gives a tenant two cell rows, the account-to-cell mapping SHALL name exactly one active destination: the old cell until the cutover transaction, then the new cell. The gateway SHALL route by that mapping, not by how many cell rows the tenant has, so a move SHALL NOT make the mapping ambiguous.

#### Scenario: A tenant during a move

- **WHEN** a tenant has its old cell, marked `read_only` for a move, and a new cell that the import is filling
- **THEN** the gateway routes the tenant's requests only to the old cell, and does not fail closed for an ambiguous mapping

#### Scenario: After cutover

- **WHEN** the cutover transaction marks the old cell `deleted`
- **THEN** the gateway routes the tenant's next request only to the new cell
