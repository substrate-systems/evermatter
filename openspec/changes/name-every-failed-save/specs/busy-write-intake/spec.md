## ADDED Requirements

### Requirement: A refusal the store retained ends the save failed, not unknown

A replayed save that reached the store's commit point and then ended in a refusal that the intake or the store retained for that receipt SHALL end `failed` with that refusal's public code, message and remediation and `committed: false`. Only a save whose commit cannot be proven or ruled out SHALL end `MUTATION_OUTCOME_UNKNOWN`. A held candidate that the store refuses for its value SHALL raise the same definite refusal as the file backend.

#### Scenario: A refused value ends failed with its reason

- **WHEN** a queued save's replay starts after the store's commit point and the store refuses its value with `SCHEMA_ENUM`
- **THEN** the save ends `failed` with `SCHEMA_ENUM`, its message and its remediation
- **AND** its receipt says `committed: false`

#### Scenario: An unproven commit stays unknown

- **WHEN** a replay reached its commit and no refusal was retained for its receipt
- **AND** the commit can be neither proven nor ruled out
- **THEN** the save ends `failed` with `MUTATION_OUTCOME_UNKNOWN`

### Requirement: A receipt lookup repeats until it can verify

When the login or the store cannot be verified within one round, the service SHALL repeat the whole bounded lookup in the same call, in equal rounds for every kind of reference, until it verifies or `min(20 s, request budget - delivery reserve)` has passed from entry. An error that is no typed refusal SHALL count as not verified and be logged at warning with its class, never as a missing reference. A foreign and a missing reference SHALL take the same rounds and answer alike.

#### Scenario: The first round cannot verify and the second can

- **WHEN** the first round of an exact lookup of the sender's own receipt ends before the login or the store is verified
- **THEN** a later round of the same call returns the receipt

#### Scenario: An unexpected error is not a missing receipt

- **WHEN** a round of the lookup raises an error that is no typed refusal
- **THEN** the call answers `QUEUED_WRITE_STATUS_UNAVAILABLE` after the repeat total, not `QUEUED_WRITE_NOT_FOUND`
- **AND** the log holds one warning that names the error's class and no reference

#### Scenario: A foreign and a missing reference answer alike

- **WHEN** one lookup names another login's receipt and another names no receipt
- **THEN** both answer `QUEUED_WRITE_NOT_FOUND` after the same rounds

#### Scenario: A lookup that never verifies answers retryably

- **WHEN** no round verifies the login or the store before the repeat total ends
- **THEN** the call answers `QUEUED_WRITE_STATUS_UNAVAILABLE` and carries no late allowance

### Requirement: A failed save is named on its sender's next owner reply

After its count line, the `save_notice` SHALL name up to five failed saves of the caller's client registration, newest first: what each was, which note, why (the public code and message) and what to do. A later sign-in of the registration SHALL be told only while it has no connector restriction. Another registration SHALL see only counts. A save stays named until it is dismissed, superseded by a later applied save of the same target and digest, or settled as committed.

#### Scenario: A failed save is named until it is dismissed

- **WHEN** a login's save fails with a public refusal
- **THEN** every owner reply to that login carries a line that names the tool, the note, the code, the message and the reference
- **AND** the line goes when the owner dismisses the save

#### Scenario: A later sign-in of the same client is told

- **WHEN** a client signs in again after a save of its earlier login failed
- **THEN** the new login's next owner reply names that save

#### Scenario: A registration with a connector restriction sees the count

- **WHEN** the later sign-in has a connector restriction
- **THEN** its notice holds the count line alone

#### Scenario: Another client sees no names

- **WHEN** a second client registration's login replies after the first client's save failed
- **THEN** its `unsettled_writes` counts the save as another login's and names no title or reference
- **AND** its notice names nothing

#### Scenario: A save that commits leaves the notice

- **WHEN** a save is named as not confirmed and later settles as committed
- **THEN** no later notice names it

#### Scenario: A queued save is never named

- **WHEN** a save is queued and then applies
- **THEN** no notice names it at any time

#### Scenario: More than five failures are counted

- **WHEN** the registration holds seven failed saves
- **THEN** the notice names the newest five and says "And 2 more; see review."

### Requirement: Naming failed saves reads a bounded number of rows

The notice SHALL read the registration's names with one counts query over its scopes and at most two indexed seeks of five rows for each of up to eight scopes. The read SHALL NOT query once per save. The notice SHALL keep its 50 ms read bound and its cached counts, and SHALL drop the names when the read cannot finish.

#### Scenario: Names add no per-save query

- **WHEN** the registration holds fifty failed saves instead of seven
- **THEN** one notice read runs the same number of statements

### Requirement: An answer about an accepted save names that save's receipt

When a save has been accepted, a refusal that the service raises about that save in the same request (`MUTATION_ACKNOWLEDGEMENT_PENDING` past its ceiling, or `QUEUED_WRITE_STATUS_UNAVAILABLE` at the final login check) SHALL carry the save's own receipt reference, which the sender reads until the outcome is final. A file create or append gets the receipt but is never queued when busy. A refusal before acceptance has no receipt and is final.

#### Scenario: A request past its ceiling is receipted while the issuer cannot confirm its login

- **WHEN** a save runs past its request ceiling and the issuer cannot confirm the sender's login
- **THEN** the call answers not confirmed yet with the save's receipt reference
- **AND** the receipt settles once the save commits

#### Scenario: A file create past its ceiling is receipted and not queued

- **WHEN** a file create runs past its request ceiling
- **THEN** the call answers not confirmed yet with the save's receipt reference
- **AND** a file create that finds the boundary busy is refused as before and queues nothing

#### Scenario: The final login check ends an accepted save

- **WHEN** the issuer cannot confirm the login at the final check of a save that was accepted
- **THEN** the refusal is `QUEUED_WRITE_STATUS_UNAVAILABLE` and names that save's receipt reference

### Requirement: A named failure is withheld when the final login check cannot confirm the login

A reply that would name a failed save SHALL carry the count line alone when the final login check of a signed login cannot confirm the login, as it does for the `unsettled_writes` block.

#### Scenario: An unverifiable login is told the count alone

- **WHEN** the final login check of a reply that holds a named failure cannot confirm the login
- **THEN** the reply carries no title, code or reference of that save and its notice holds the count line
