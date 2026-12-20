## ADDED Requirements

### Requirement: A commitment value may mark agreed work
A Planning `commitment` value MAY declare the boolean registry attribute `agreed`. No other Planning value SHALL
declare it. The shipped values SHALL set `agreed: true` on `commitment.committed` and `agreed: false` on
`commitment.uncommitted` and `commitment.considering`. A vault commitment value MAY set it. The census SHALL pass
each plan row's commitment attributes through.

#### Scenario: The shipped values
- **WHEN** a reader asks the registry for `commitment.committed` and `commitment.considering`
- **THEN** the first carries `agreed: true` and the second carries `agreed: false`

#### Scenario: A vault commitment value
- **WHEN** the owner saves the vault value `commitment.promised` with `agreed: true`
- **THEN** the save is accepted, and the census rows under that commitment carry `agreed: true`

#### Scenario: The attribute on another field
- **WHEN** the owner saves a `horizon` value with `agreed: true`
- **THEN** the save is refused with a message that `agreed` applies to a commitment only

#### Scenario: A value that is not a boolean
- **WHEN** the owner saves a commitment value with `agreed: "yes"`
- **THEN** the save is refused with a message that `agreed` is true or false
