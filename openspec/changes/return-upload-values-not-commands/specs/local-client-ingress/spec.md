## MODIFIED Requirements

### Requirement: The send step reports a refused part

When the server refuses a part, so that the offset does not advance, the packaged block SHALL print the server's JSON body as it is and SHALL exit with a non-zero status. The block SHALL print no HTTP status line and no header text. The agent SHALL read the reason from the body's `outcome`.

#### Scenario: A part refused as busy

- **WHEN** the server answers a part with 503 and a body that carries a code, a reason and an `outcome`
- **THEN** the block prints that body and exits non-zero
