## ADDED Requirements

### Requirement: A save whose login check cannot finish is accepted and verified before the replay

The intake SHALL accept an eligible save from a signed-in login whose check cannot finish when the save arrives. Its reply SHALL name only that save's reference, state and acceptance time. The drainer SHALL verify the login before the replay, as for every save from a signed-in login. A login that the issuer reports as ended when the save arrives SHALL be refused at admission.

#### Scenario: A save whose login check cannot finish is applied once the login is verified

- **WHEN** a signed-in login sends an eligible save that the intake accepts
- **AND** the issuer cannot finish checking that login within the admission allowance
- **THEN** the intake accepts the save and returns the ordinary receipt, with no queue position
- **AND** the drainer verifies the login before the replay and applies the save once the login is verified

#### Scenario: A login found ended at the replay never applies the save

- **WHEN** the intake accepted a save while the issuer could not finish checking its login
- **AND** the issuer reports that login as ended when the drainer verifies it before the replay
- **THEN** the save is recorded `failed` with `INTAKE_LOGIN_REVOKED`, and its arguments are never applied
- **AND** the owner's list and the next eligible reply name that failure

#### Scenario: A login that has ended is refused at admission

- **WHEN** a signed-in login sends an eligible save that the intake would accept
- **AND** the issuer reports that login as ended
- **THEN** the intake refuses the save and stores nothing
