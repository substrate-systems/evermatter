## ADDED Requirements

### Requirement: An unresolved effect holds its identical call for a bounded time

A save with an unresolved effect SHALL hold every identical call, one with the same original identity, until its hold ends. The hold SHALL be the save's own retry window or the configured hold, whichever is longer, counted from the time that the outcome was recorded. The configured hold SHALL default to 600 seconds. A held call SHALL run nothing, and its reply SHALL say that the save is not confirmed and when the same save can be sent again.

#### Scenario: An implicit-key save is held for its retry window

- **WHEN** a save sent without an idempotency key ends with an unknown effect
- **AND** the same call arrives 4 minutes later
- **THEN** no write runs
- **AND** the reply says that the save is not confirmed and that the same save can be sent again in about 6 minutes
- **AND** the same call 11 minutes after the outcome runs as a new save

#### Scenario: An explicit-key save is held for its retry window

- **WHEN** a save sent with an idempotency key ends with an unknown effect
- **AND** the same key and arguments arrive 2 hours later
- **THEN** no write runs
- **AND** the same call 25 hours after the outcome runs as a new save

#### Scenario: A longer configured hold keeps a save held

- **WHEN** the configured hold is 1 hour
- **AND** the same call of a save sent without an idempotency key arrives 30 minutes after its unknown outcome
- **THEN** no write runs

#### Scenario: A held reply names no command

- **WHEN** an unknown save holds a call
- **THEN** the reply's first sentence names neither a command nor an error code
- **AND** its retry hint gives the wait

### Requirement: The idempotency claim of an unresolved save ends with its hold

For a save that the intake or the kept-save seam records, the idempotency claim of the identity that ran SHALL end with the hold when that identity is called again. No background expiry SHALL remove it. Every other mutation SHALL keep its unknown claim.

#### Scenario: A kept save whose outcome is unknown runs again after its hold

- **WHEN** an interactive covered save ends `MUTATION_OUTCOME_UNKNOWN` and its row is kept
- **AND** the same call arrives after its hold
- **THEN** the call commits once
- **AND** the kept row leaves the notice

#### Scenario: An open receipt that replayed through its call's identity runs again after its hold

- **WHEN** an open receipt's replay through the call's own identity ends with an unknown effect
- **AND** the same call arrives after its hold
- **THEN** the call commits once

#### Scenario: Another mutation keeps its unknown claim

- **WHEN** a mutation that neither the intake nor the kept-save seam records ends with an unknown outcome
- **AND** the same call arrives after the hold
- **THEN** the reply is `MUTATION_OUTCOME_UNKNOWN` and no write runs

### Requirement: An identical call from another sign-in is answered by the earlier save's state

When the newest retained save under a call's original identity belongs to another login, or the caller may not read its receipt, the intake SHALL answer from that save's state and SHALL NOT return its reference or arguments. An open save, an applied save within its retry window and an unresolved effect within its hold SHALL run nothing, and the reply SHALL say which of the three it is. Only a caller of the same client registration that may read stored details SHALL receive the stored outcome.

#### Scenario: An earlier sign-in's save is still queued

- **WHEN** a save of one sign-in is queued
- **AND** a later sign-in of the same client sends the same call
- **THEN** no write runs and only one commit results
- **AND** the reply says that an identical save is on its way and will land on its own
- **AND** the reply names no reference

#### Scenario: An earlier sign-in's save landed

- **WHEN** a save of one sign-in applied within its retry window
- **AND** a later sign-in of the same client that may read stored details sends the same call
- **THEN** no write runs
- **AND** the reply says that it is saved and carries the save's outcome without its reference

#### Scenario: An earlier sign-in's save is not confirmed

- **WHEN** a save of one sign-in ended with an unknown effect
- **AND** a later sign-in of the same client sends the same call within the save's hold
- **THEN** no write runs
- **AND** the reply says that the save is not confirmed and when the same save can be sent again, and names no reference

#### Scenario: A restricted sign-in learns the state alone

- **WHEN** a save of one sign-in applied
- **AND** a later sign-in with a connector restriction sends the same call
- **THEN** no write runs
- **AND** the reply says that it is saved and carries no stored outcome

### Requirement: An identical call from another sign-in runs when the earlier save did not land

A refusal with `committed: false`, a save that gave up with its effect proved, and an unresolved effect after its hold SHALL let an identical call from another sign-in run as a new save under the caller's own login.

#### Scenario: An earlier sign-in's save was refused

- **WHEN** a queued save failed with `INTAKE_LOGIN_REVOKED` because its sign-in ended
- **AND** a later sign-in of the same client that may read stored details sends the same call within the retry window
- **THEN** the call runs and applies under the later sign-in
- **AND** the refused save leaves the notice

### Requirement: Evidence settles an unresolved effect before it is named

A queued save whose replay ends with an unresolved effect SHALL first take the target check of its effect kind, as a kept save does. A match SHALL end it applied and marked inferred. A save that settles through an earlier claim SHALL be settled from that claim once the claim records a definite outcome, as the replay would settle it. A matching resend SHALL read that claim first. The sweep SHALL read it while the save's hold lasts, at most 64 such saves in one pass, and SHALL never run a save.

#### Scenario: A queued update whose fields match ends applied

- **WHEN** a queued Records update's replay ends with an unknown effect
- **AND** the row holds every value that the update sent
- **THEN** the save ends applied and marked inferred
- **AND** no notice names it

#### Scenario: A claim that completes later settles the save

- **WHEN** an open receipt's replay ends with an unknown effect while its claim still runs in another process
- **AND** that claim then completes
- **THEN** the next sweep pass ends the save applied, or `SAVE_INCOMPLETE` naming the parts that it left out
- **AND** a matching resend before that pass gets the applied answer

#### Scenario: A claim that stays unknown changes nothing

- **WHEN** the claim of such a save holds an unknown outcome
- **THEN** the sweep leaves the save as it is and runs nothing

## MODIFIED Requirements

### Requirement: The originating login owns connector receipt disclosure

A signed personal receipt SHALL be available only to its originating owner account, client, and login, or to local administrative recovery. The issuer SHALL verify the login before connector release, except for a new save's own reference in the reply that accepts it. Lookup SHALL give identical results for missing and out-of-scope receipts. Lists, counts, and `unsettled_writes` SHALL apply the same authority, except that every verified owner login receives the count of failed saves that other logins sent, with no detail of those saves. A resend that shares an earlier save's original identity, and may not read its receipt, SHALL receive only what "An identical call from another sign-in is answered by the earlier save's state" allows, never the earlier save's reference or arguments.

#### Scenario: Another owner client checks a receipt

- **WHEN** a second client on the owner account asks for the first client's receipt
- **THEN** the result matches a missing reference
- **AND** the second client does not see the receipt in lists or in the counts of its own saves
- **AND** the second client's `unsettled_writes` counts the receipt only when it failed and is not dismissed, without its title, arguments, reference or time

#### Scenario: A later sign-in of the same client is told by the save notice

- **WHEN** a save that one login of a client sent fails
- **AND** a later sign-in of the same client registration has no connector restriction
- **THEN** only its save notice names that save, as `name-every-failed-save` says
- **AND** its `unsettled_writes` counts the save without title, argument, reference or time

#### Scenario: A newly signed-in client retries an older login's save

- **WHEN** the same client resends a recognised write using the same original identity after signing in again
- **THEN** the service answers with the earlier save's state, or runs the call as a new save, as "An identical call from another sign-in is answered by the earlier save's state" says
- **AND** the answer does not disclose the earlier login's reference or arguments
- **AND** it carries the earlier save's stored outcome only when the caller may read stored details

#### Scenario: The issuer cannot confirm a previously valid login

- **WHEN** a connector has cached evidence for a login that the issuer cannot confirm
- **THEN** the connector receives no reference, arguments, outcome, counts, or unsettled saves of an earlier save
- **AND** a new save is accepted within its login's bound, except a fetched Source, as "A new save whose login check cannot finish is accepted and verified before the replay" specifies, and its reply, or the refusal of a save it has just sent, names only that save's own reference (`name-every-failed-save`)
- **AND** a lookup that the service could not verify before reading a receipt, after it repeated the lookup for the time that `name-every-failed-save` allows, or a list or resend that it could not verify, returns a retryable refusal, not a missing reference
- **AND** a status reply marks only its intake counts unknown
- **AND** the next reply that confirms the login names the unsettled saves that this reply could not disclose

#### Scenario: A token refresh keeps the same login

- **WHEN** a connector refreshes its token and the issuer confirms the same login
- **THEN** that login can still check its receipt
- **AND** a resend using the same original identity runs no new write while the earlier save holds its claim
- **AND** the resend returns the receipt when the service can verify the stored login

#### Scenario: An owner recovers a legacy receipt

- **WHEN** an owner uses the existing local administrative intake command to open a receipt with no verified client binding
- **THEN** the receipt remains available with the recorded outcome and arguments
- **AND** an authenticated connector cannot look up the legacy receipt through a different ingress

#### Scenario: A refresh leaves older access identifiers outside the index

- **WHEN** a verified login's indexed results may omit older access identifiers
- **THEN** lists, counts, and `unsettled_writes` mark their coverage partial and withhold queue position
- **AND** `unsettled_writes` counts a failed save under an older access identifier that the issuer matched to the login as its own, never as another login's
- **AND** a login with no older access identifier gets complete coverage and its queue position
- **AND** the drainer can restore exact lookup after it verifies an older access identifier with the issuer
- **AND** matching a reference starts no issuer lookup for that reference

#### Scenario: Two older receipts precede a token refresh

- **WHEN** a legacy receipt for a previous access identifier lacks a stored family
- **AND** the latest retained receipt for that write identity belongs to another login
- **THEN** the original login can recover the earlier receipt by exact reference
- **AND** a resend that cannot verify the earlier receipt runs no new write

#### Scenario: A legacy owner ingress asks for a signed receipt

- **WHEN** a legacy owner ingress without a client login asks for a personal connector's receipt
- **THEN** the lookup matches a missing reference
- **AND** the local administrative recovery command can still read the receipt

### Requirement: A resend of a queued save runs nothing

On a matching resend, the intake SHALL keep the claim of an open save, of an unresolved effect within its hold, and of a confirmed outcome within its retry window. Turning acceptance off SHALL preserve existing claims. Only current receipt authority can obtain the reference and arguments; another sign-in obtains only what the other-sign-in requirements allow. The same identity with a different payload SHALL remain a different save.

#### Scenario: HTTP begins serving before the drainer starts

- **WHEN** the HTTP service accepts requests before the drainer starts
- **THEN** a matching resend receives its retained receipt under current authority
- **AND** when the service cannot verify durable claims it returns a retryable refusal without executing the save
- **AND** it accepts no new queued save before the drainer starts

#### Scenario: A resend while queued runs nothing

- **WHEN** the login that sent a queued save resends the same call with the same idempotency identity
- **THEN** the reply is the same queued receipt
- **AND** only one commit results

#### Scenario: An authorization session accompanies a resend

- **WHEN** an owner resends an open or applied write with the same execution identity and a verified authorization session
- **THEN** the intake preserves the earlier claim and runs no new write
- **AND** the authorization session receives the earlier save's state and no receipt details

#### Scenario: A reused identity with a different payload is a different save

- **WHEN** a save is queued
- **AND** the caller sends a different payload with the same idempotency key
- **THEN** both saves are applied as separate commits

#### Scenario: A resend after an unresolved effect keeps the same failure receipt

- **WHEN** a queued save fails with `MUTATION_OUTCOME_UNKNOWN`
- **AND** after restart the originating login resends the same call before the save's hold ends
- **THEN** the reply names the original receipt and says that the save is not confirmed, not that it failed
- **AND** it says when the same save can be sent again
- **AND** the service does not execute a new write

#### Scenario: An unresolved effect outlives its hold

- **WHEN** a queued save fails with `MUTATION_OUTCOME_UNKNOWN`
- **AND** the originating login resends the same call after the save's hold ends
- **THEN** the call runs as a new save, and its reply leads with that save's own outcome
- **AND** the earlier receipt closes when the new save applies, as "A named failure clears only by its own call, a redeem, a settlement or the person" says

#### Scenario: A save commits before cleanup fails

- **WHEN** the canonical writer confirms a commit with a cleanup failure
- **THEN** the originating login can recover the same receipt with the commit confirmed and the failure reason
- **AND** the intake does not execute the save again

#### Scenario: An older release created two receipts

- **WHEN** more than one retained terminal receipt matches the originating login's resend
- **THEN** the service returns the latest matching receipt eligible for retry
- **AND** when the owner dismisses that receipt, a resend can find the surviving receipt before and after restart

### Requirement: A resend of a save that gave up with its effect proved queues it again

The resend rule: a matching resend from the login that sent a failed save SHALL queue it again only when the save gave up at the end of the head wait with its effect proved: no attempt reached its commit, or the last attempt of a partly stored batch proved each file's outcome. It SHALL queue the save under the same reference at the tail of the queue, until the owner dismisses it, unless the save's original identity already holds a completed outcome within its retry window, which SHALL answer instead. A matching resend from another sign-in SHALL run as a new save under its own login. A resend from the login that sent any other failed save SHALL return its failed receipt and run no write: a definite refusal within its retry window, and an unresolved effect until its hold ends.

#### Scenario: A resend after a give-up queues the same save again

- **WHEN** a save gave up at the head of the queue and no attempt reached its commit
- **AND** the caller sends the same save again, even after its retry window has passed
- **THEN** the resend returns the same reference as queued
- **AND** the save is applied once the dependency is available again
- **AND** a resend of a gave-up save whose commit is unknown returns its failed receipt and runs no write until its hold ends
- **AND** a resend of a save that failed for any other reason returns its failed receipt and runs no write within its retry window

#### Scenario: A resent give-up queues behind later saves

- **WHEN** a save gave up at the head of the queue with no attempt reaching its commit
- **AND** another save was accepted after the give-up and is still queued
- **AND** the caller sends the gave-up save again
- **THEN** the save behind which it queues is applied first, and the resent save after it

#### Scenario: A later sign-in sends a gave-up save again

- **WHEN** a save of one sign-in gave up at the head of the queue and no attempt reached its commit
- **AND** a later sign-in of the same client sends the same save
- **THEN** the call runs as a new save under the later sign-in
- **AND** the gave-up save closes when the new save applies

#### Scenario: A give-up whose identical save landed is not queued again

- **WHEN** a later sign-in's identical save landed after an earlier sign-in's save gave up
- **AND** the earlier sign-in sends the same save again within the retry window
- **THEN** the call returns the landed save's result
- **AND** the gave-up save is not queued again, and only one commit results

### Requirement: A named failure clears only by its own call, a redeem, a settlement or the person

A queued failure SHALL leave the notice when its own call runs again, applies, and its settlement write completes. It SHALL otherwise leave only when the person dismisses it. The clearing call may come from any scope of the same client registration whose caller may read stored details. A later save to the same target SHALL NOT clear it. A caller that may not read stored details SHALL clear only its own scope. A not-confirmed save, queued or kept, SHALL leave only when it is settled, dismissed, or closed by its own call that runs again and applies.

#### Scenario: The same call sent again clears a queued failure

- **WHEN** a queued observation ends failed and the same call then runs again and applies
- **THEN** the sender's next notice names no failure

#### Scenario: A later sign-in's identical call clears the earlier login's failure

- **WHEN** one login's queued save fails and a later sign-in of the same client runs the same call and it applies
- **THEN** the notice names that failure no longer
- **AND** a failed save of another call stays named

#### Scenario: A replayed resend does not clear the failure

- **WHEN** a save was definitely refused and the sender sends the same call under an implicit key inside its own idempotency scope before 600 s pass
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

#### Scenario: A not-confirmed save closes when its own call lands

- **WHEN** a save of one sign-in ended not confirmed
- **AND** after its hold, a sign-in of the same client that may read stored details runs the same call and it applies
- **THEN** the notice names the not-confirmed save no longer
- **AND** the reply that applied the call says once that an identical save sent earlier was never confirmed, when the save adds content

### Requirement: A named line says only what the agent can do with that save

The first sentence of a named line SHALL be what the agent tells the person. What follows SHALL address the agent and may name a tool. The public remediation SHALL be quoted as written. No error code or raw refusal text SHALL appear. When a later save wrote the same target, the line SHALL carry the read-and-check step instead of "correct it and send it again". A not-confirmed save's line SHALL tell the agent to read its target once and to send the same save again when it is missing, and SHALL NOT ask the person to settle it.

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

#### Scenario: A not-confirmed save names what the agent does

- **WHEN** a queued or kept save is not confirmed
- **THEN** its line says to read its target once and to send the same save again when it is missing
- **AND** it says that nothing more is needed when the target holds it
- **AND** it does not ask the person to settle it and names no command
- **AND** a prepared dismissal still says that the outcome is not known, not that the save did not save

#### Scenario: An untitled save is named by its file name

- **WHEN** a save with no title targets a note in a folder
- **THEN** its line names the note by its file name, not by its vault path
