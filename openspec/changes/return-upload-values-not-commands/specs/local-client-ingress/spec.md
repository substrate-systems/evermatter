## MODIFIED Requirements

### Requirement: The send step reports a refused part

When the server refuses a part, so that the offset does not advance, the block SHALL print the server's `outcome` and SHALL exit with a non-zero status. The block SHALL print no raw HTTP text.

#### Scenario: A part refused as busy

- **WHEN** the server answers a part with 503 and a code and reason
- **THEN** the block prints the answer's `outcome` and exits non-zero
