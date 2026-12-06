## ADDED Requirements

### Requirement: A new save whose login check cannot finish is accepted and verified before the replay

The intake SHALL accept a new save whose identity has no receipt from a signed-in login whose check cannot finish when the save arrives. Its reply SHALL name only that save's reference, state and acceptance time. The drainer SHALL verify the login before the replay. A send from such a login that meets an existing receipt SHALL get the retryable refusal. A login that the issuer reports as ended when the save arrives SHALL be refused at admission.

#### Scenario: A save whose login check cannot finish is applied once the login is verified

- **WHEN** a signed-in login sends a new save that the intake accepts
- **AND** the issuer cannot finish checking that login within the admission allowance
- **THEN** the intake accepts the save and returns the ordinary receipt, with no queue position
- **AND** the reply carries the receipt even when the issuer still cannot answer the release check
- **AND** the drainer verifies the login before the replay and applies the save once the login is verified

#### Scenario: A send that meets an existing receipt is refused while the login check cannot finish

- **WHEN** the issuer cannot finish checking a signed-in login
- **AND** that login sends a save whose identity meets an open receipt, a retained claim or a stored Source with the same content
- **THEN** the intake answers with the retryable refusal and names no receipt

#### Scenario: A login that has ended is refused at admission

- **WHEN** a signed-in login sends a new save that the intake would accept
- **AND** the issuer reports that login as ended
- **THEN** the intake refuses the save and stores nothing

### Requirement: Saves stored before their login is verified are bounded and settle visibly

The intake SHALL keep at most a configured number of open saves per login stored before that login is verified, and SHALL refuse a further one retryably for that login only. A fetched Source save SHALL get the retryable refusal while its login check cannot finish, and no link SHALL be fetched. A save whose login is reported ended before the replay SHALL fail unapplied, and a save whose login stays unreadable through the head-of-queue wait SHALL fail with its arguments kept.

#### Scenario: A login found ended at the replay never applies the save

- **WHEN** the intake accepted a save while the issuer could not finish checking its login
- **AND** the issuer reports that login as ended when the drainer verifies it before the replay
- **THEN** the save is recorded `failed` with `INTAKE_LOGIN_REVOKED`, and its arguments are never applied
- **AND** the failure says that the service could not verify the login when the save arrived
- **AND** the owner's list names the failure, and the owner's replies on other logins count it

#### Scenario: A login that stays unreadable fails its save at the end of the head-of-queue wait

- **WHEN** the intake accepted a save while the issuer could not finish checking its login
- **AND** the issuer still cannot answer for that login when the head-of-queue wait ends
- **THEN** the save is recorded `failed` with `INTAKE_LOGIN_UNREADABLE`, its arguments are never applied and stay kept
- **AND** the failure says that the service could not verify the login

#### Scenario: One login's unverified saves are bounded without touching other logins

- **WHEN** a login whose check cannot finish already holds the configured number of open saves stored before its login is verified
- **AND** that login sends another new save
- **THEN** the intake answers with the retryable capacity refusal and keeps no copy of the input
- **AND** a new save from another login is still accepted

#### Scenario: A login that the issuer verifies leaves the bound

- **WHEN** a login holds the configured number of open saves stored before its login is verified
- **AND** an admission or release check for that login then verifies it
- **THEN** those saves stop counting against the bound
- **AND** the login's next new save is accepted even when its own check cannot finish
- **AND** the drainer still verifies the login before each replay

#### Scenario: A fetched Source is not fetched while the login check cannot finish

- **WHEN** the issuer cannot finish checking a signed-in login
- **AND** that login sends a Source save whose files the service would fetch from links
- **THEN** the intake answers with the retryable refusal, fetches no link and stores nothing
