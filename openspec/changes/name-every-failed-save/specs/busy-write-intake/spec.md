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

When the login or the store cannot be verified within one round, the service SHALL repeat the lookup in the same call, in equal rounds, until it verifies or `min(20 s, request budget - delivery reserve)` has passed. A check that cannot read its store, and any error that is no typed refusal, SHALL count as not verified and be logged at warning with its class. Only a refused login and the receipt's own ownership refusal SHALL answer missing, alike for a foreign and a missing reference.

#### Scenario: The first round cannot verify and the second can

- **WHEN** the first round of an exact lookup of the sender's own receipt ends before the login or the store is verified
- **THEN** a later round of the same call returns the receipt

#### Scenario: An unexpected error is not a missing receipt

- **WHEN** a round of the lookup raises an error that is no typed refusal
- **THEN** the call answers `QUEUED_WRITE_STATUS_UNAVAILABLE` after the repeat total, not `QUEUED_WRITE_NOT_FOUND`
- **AND** the log holds one warning that names the error's class and no reference

#### Scenario: A login check that cannot read its store is not a missing receipt

- **WHEN** the login check of a lookup of the sender's own receipt fails with a store or operating-system error in its first round and reads in the second
- **THEN** the second round returns the receipt
- **AND** a store that fails in every round answers `QUEUED_WRITE_STATUS_UNAVAILABLE` after the repeat total, never `QUEUED_WRITE_NOT_FOUND`

#### Scenario: A foreign and a missing reference answer alike

- **WHEN** one lookup names another login's receipt and another names no receipt
- **THEN** both answer `QUEUED_WRITE_NOT_FOUND` after the same rounds

#### Scenario: A lookup that never verifies answers retryably

- **WHEN** no round verifies the login or the store before the repeat total ends
- **THEN** the call answers `QUEUED_WRITE_STATUS_UNAVAILABLE` and carries no late allowance

### Requirement: A failed save is named on its sender's next owner reply

After its count line, the `save_notice` SHALL name up to five failed saves of the caller's client registration, newest first. Each named line SHALL open with the sentence the agent tells the person, naming the save plainly. The rest SHALL address the agent and may name a tool. The public remediation SHALL be quoted as written. No error code or raw refusal text SHALL appear in the line. It SHALL put each save's reference, code, tool and the refusal's own words in one diagnostics line, not in the named lines. A later sign-in of the registration SHALL be told only while it has no connector restriction. Another registration SHALL see only counts.

#### Scenario: A failed save is named until it is cleared

- **WHEN** a login's save fails with a public refusal
- **THEN** every owner reply to that login carries a line that names the note and the plain reason
- **AND** a diagnostics line carries the reference, the code, the tool and the refusal's words, and no named line does
- **AND** the lines go when the owner dismisses the save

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

#### Scenario: A queued save is never named

- **WHEN** a save is queued and then applies
- **THEN** no notice names it at any time

#### Scenario: More than five failures are counted

- **WHEN** the registration holds seven failed saves
- **THEN** the notice names the newest five and says "And 2 more; see review."

### Requirement: A named failure clears only by its own call, a redeem, a settlement or the person

A queued failure SHALL leave the notice when its own call runs again, applies, and its settlement write completes. It SHALL otherwise leave only when the person dismisses it. The clearing call may come from any scope of the same client registration whose caller may read stored details. A later save to the same target SHALL NOT clear it. A caller that may not read stored details SHALL clear only its own scope. A not-confirmed save SHALL leave only when it is settled or dismissed.

#### Scenario: The same call sent again clears a queued failure

- **WHEN** a queued observation ends failed and the same call then runs again and applies
- **THEN** the sender's next notice names no failure

#### Scenario: A later sign-in's identical call clears the earlier login's failure

- **WHEN** one login's queued save fails and a later sign-in of the same client runs the same call and it applies
- **THEN** the notice names that failure no longer
- **AND** a failed save of another call stays named

#### Scenario: A replayed resend does not clear the failure

- **WHEN** the sender sends the same call inside its own idempotency scope before 600 s pass
- **THEN** the call receives the failed receipt and does not run
- **AND** the notice still names the failure

#### Scenario: A busy store can delay clearing

- **WHEN** the settlement bookkeeping cannot finish within its write bound
- **THEN** the failure can stay named after its call landed

#### Scenario: A caller that may not read stored details clears only its own

- **WHEN** a login with a connector restriction sends the same call as another login's failure and it applies
- **THEN** that failure stays named to the registration's other logins

#### Scenario: An unrelated edit does not clear a failed edit

- **WHEN** a queued edit of a note ends failed and another edit of that note applies
- **THEN** the notice still names the failed edit

#### Scenario: A corrected save leaves the failed one named

- **WHEN** a queued update ends failed and the agent sends a corrected update that applies
- **THEN** the notice still names the failed update and says that the agent can prepare its dismissal for the person to confirm

#### Scenario: An unrelated observation does not clear a failed one

- **WHEN** a queued observation added to a note ends failed and a later observation is added to the same note and applies
- **THEN** the notice still names the failed observation

#### Scenario: A not-confirmed save stays until it is settled

- **WHEN** a later save to the target of a not-confirmed save applies
- **THEN** the notice still names the not-confirmed save

### Requirement: A named line says only what the agent can do with that save

The first sentence of a named line SHALL be what the agent tells the person. What follows SHALL address the agent and may name a tool. No error code or raw refusal text SHALL appear. A failed save's line SHALL tell the agent to correct the cause and send the save again. It SHALL also say that the agent can prepare the failed one's dismissal after the corrected save lands. For a not-confirmed save, it SHALL tell the agent to read the target and check whether the save landed before resending. When a later save wrote the same target, the line SHALL carry the read-and-check step instead of "correct it and send it again". The dismissal sentence SHALL appear in the notice and in the reply's `user_summary`.

#### Scenario: A failed save says to correct it and how it is dismissed

- **WHEN** a save failed with a public refusal
- **THEN** its line says to correct it and send it again
- **AND** it says that once the corrected save has landed the agent can prepare the dismissal of the failed one for the person to confirm

#### Scenario: A refused row that the collection held names its release

- **WHEN** a queued record add ends failed because a value had the wrong type and the collection kept the row as a held candidate
- **THEN** its line says to send it again with the held candidate's identifier and the corrected value

#### Scenario: A later save changes the next step

- **WHEN** a later save wrote the same target as a failed save
- **THEN** its line carries the read-and-check step
- **AND** it does not say to correct it and send it again

#### Scenario: A not-confirmed save says to check first

- **WHEN** a kept save is not confirmed
- **THEN** its line says to read the target and check whether it landed
- **AND** it does not say to send the save again

#### Scenario: A not-confirmed queued save offers no settlement

- **WHEN** a queued save is not confirmed
- **THEN** its line says to read the target, to prepare the dismissal if the save landed and to send it again if it did not
- **AND** it does not say that the person settles it
- **AND** the prepared dismissal says that the outcome is not known, not that the save did not save

#### Scenario: An untitled save is named by its file name

- **WHEN** a save with no title targets a note in a folder
- **THEN** its line names the note by its file name, not by its vault path

### Requirement: The review reads and dismisses every save that the notice names

A caller SHALL read, and prepare the dismissal of, every save that the notice names to it: its own failed or kept saves, a failed queued save included, and a failed or kept save of another sign-in of its client registration when it may read stored details. A caller that may not, and another registration, SHALL get `QUEUED_WRITE_NOT_FOUND`. A failed queued save SHALL take a dismissal only.

#### Scenario: A queued save that failed in its replay is dismissed by its sender

- **WHEN** a queued save ends failed in its replay and its sign-in prepares the dismissal and the person confirms it
- **THEN** the save is removed and the notice names no failure

#### Scenario: A later sign-in of the same client reads and prepares the dismissal

- **WHEN** the notice names an earlier sign-in's failed save to a later sign-in of the same client
- **THEN** that sign-in reads the save by its reference and prepares its dismissal
- **AND** another client registration gets `QUEUED_WRITE_NOT_FOUND` for the same reference

#### Scenario: A caller that may not read stored details gets nothing

- **WHEN** a later sign-in with a connector restriction names the earlier sign-in's save by its reference
- **THEN** its read and its prepare answer `QUEUED_WRITE_NOT_FOUND`

### Requirement: A later sign-in redeems a kept save that the notice names to it

A caller SHALL redeem a kept save of another sign-in of its client registration when it may read stored details. The redeem SHALL commit under the caller's own principal and constraints. A caller that may not, and another registration, SHALL get `QUEUED_WRITE_NOT_FOUND`.

#### Scenario: A later sign-in completes an earlier sign-in's kept save

- **WHEN** the notice names an earlier sign-in's kept save to a later sign-in of the same client
- **THEN** that sign-in redeems it with a corrected call and the note lands
- **AND** a caller with a connector restriction, or another client registration, gets `QUEUED_WRITE_NOT_FOUND` for the same reference

### Requirement: Naming failed saves reads a bounded number of rows

The notice SHALL read the registration's counts as one range aggregate for each count table, however many scopes it holds. It SHALL consider the caller's own scopes and at most 64 further holding scopes in sort order. It SHALL rank each candidate scope with at most two indexed seeks. It SHALL then read each of the eight newest scopes with at most two indexed seeks. A failed seek reads at most five rows; a kept seek reads at most five rows plus the rows still in grace. The read SHALL NOT query once per save. A reply SHALL wait at most 50 ms for its refresh, which SHALL read the names inside a bound of its own; one whose names run past it SHALL keep its counts, go without names, warn and retry them after 5 s.

#### Scenario: Names add no per-save query

- **WHEN** the registration holds fifty failed saves instead of seven
- **THEN** one notice read runs the same number of statements

#### Scenario: Names that run past the bound are dropped, not the counts

- **WHEN** a read finishes its counts and its names pass the read bound
- **THEN** the notice holds the count line alone and the log holds a warning
- **AND** a later read after 5 s tries the names again

### Requirement: An answer about an accepted save names that save's receipt

When a save has been accepted, a refusal that the service raises about that save in the same request (`MUTATION_ACKNOWLEDGEMENT_PENDING` past its ceiling, or `QUEUED_WRITE_STATUS_UNAVAILABLE` at the final login check) SHALL carry the save's own receipt reference, which the sender reads until the outcome is final. A file create or append gets a receipt but is never queued when busy. A refusal before acceptance has none and is final. A save that only queued SHALL be told queued, not unknown.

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

#### Scenario: An edit that only queued is told queued

- **WHEN** the issuer cannot confirm the login at the final check of an edit that queued behind a busy boundary
- **THEN** the refusal says the save is queued as its reference and will apply, with the queued state
- **AND** it names no path and does not tell the agent to check whether the note is there

### Requirement: A named failure is withheld when the final login check cannot confirm the login

A reply that would name a failed save SHALL carry the count line alone when the final login check of a signed login cannot confirm the login, as it does for the `unsettled_writes` block, and SHALL log that the names were withheld. A status reply whose counts that check withholds SHALL carry no named failure either, on every transport. That check SHALL draw on slots that no exact receipt lookup holds.

#### Scenario: An unverifiable login is told the count alone

- **WHEN** the final login check of a reply that holds a named failure cannot confirm the login
- **THEN** the reply carries no title, code or reference of that save and its notice holds the count line
- **AND** the log holds a warning that the names were withheld

#### Scenario: A status reply whose counts are withheld names nothing

- **WHEN** a login reads `write_intake.status` and the final login check cannot confirm the login while another login's failure is named
- **THEN** the reply reports the counts as unknown
- **AND** it carries no title, reason or `exomem://queued-write/` reference of that save

#### Scenario: A running exact lookup does not starve the check

- **WHEN** exact receipt lookups of the same client hold every slot that they may
- **THEN** the final login check of a reply that names a failure still runs
