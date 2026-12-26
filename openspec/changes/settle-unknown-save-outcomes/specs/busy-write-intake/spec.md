## ADDED Requirements

### Requirement: A store save carries its own proof

In store mode a keyed note, observation or single record save SHALL write its token first and commit proof with its content. A retry or sweep SHALL check a dead owner's token, even on an unknown claim. Presence proves the outcome at any age. For six days, absence permits another attempt only after the store atomically fences the old token. Replay SHALL use the same caller scope and input, and current access. A swept save SHALL answer once before ordinary retry expiry starts.

#### Scenario: The owner dies immediately after committing

- **WHEN** a caller repeats a save with the same key and input after its owner died just after commit
- **THEN** the reply names the saved page or row and the save does not run again
- **AND** a sweep before the retry finds the same outcome

#### Scenario: A receipt exists but the claim still runs

- **WHEN** the owner dies after writing the graph receipt and before completing the claim
- **THEN** the stored identity supplies the reply through a current access check, even though the receipt omits it

#### Scenario: The transaction rolls back

- **WHEN** the owner dies before commit and the store has no outcome for its token
- **THEN** a cancellation fences the token and the same call can run and commit once
- **AND** the dead claim ends, a queued input can run again, and a redeem returns to its kept input

#### Scenario: The store cannot answer

- **WHEN** the store cannot be read after the owner dies
- **THEN** the outcome stays unknown and no save runs until the store can answer

#### Scenario: The owner may still commit

- **WHEN** the claim owner is alive or its death cannot be proved
- **THEN** a missing outcome does not permit a second attempt

#### Scenario: A token already belongs to a save

- **WHEN** a transaction tries an already saved or cancelled attempt token
- **THEN** it stops before changing the page or row

#### Scenario: The saved page can no longer be shown

- **WHEN** the current caller cannot see the page or it has been deleted
- **THEN** both replies say “Saved. The page cannot be shown now.”
- **AND** neither the result row nor the vault-side replica exposes its title or path

#### Scenario: A retry changes the input or caller

- **WHEN** a caller changes the input under the same key
- **THEN** the call is refused
- **AND** another caller scope using that key gets none of the first caller's reply

#### Scenario: A commit prunes old proof

- **WHEN** a Python save commits after seven days of inactivity
- **THEN** it prunes a bounded batch of expired rows
- **AND** both writers protect both kinds of proof within the newest 2,000 metadata row numbers

### Requirement: Store save proof has a limited scope

Store save proof SHALL exclude replaced notes, new entities, accepted relations, plans, removed rows, bulk rows, collection definitions, episodes, calls without a retry key, batches without one main page, moves, deletes, and files.

#### Scenario: A save is outside the proof coverage

- **WHEN** the save is outside the supported scope
- **THEN** the existing recovery rules apply

### Requirement: An identical call runs again once a save's unknown outcome is recorded

Once an intake row records that a save's effect is unknown, an identical call SHALL NOT be held for that save. The call SHALL run as a new save and lead with its own outcome, unless the earlier save is read-first or a claim of it may still commit. When the call applies, it SHALL close the earlier save. When the earlier save adds content, the reply SHALL tell the agent once to tell the person if the target now holds it twice.

#### Scenario: An agent that finds a save missing sends it again at once

- **WHEN** a queued observation ends with an unknown effect
- **AND** the agent reads the note, does not find the observation and sends the same call 10 seconds later
- **THEN** the call runs and applies once
- **AND** the earlier save leaves the notice
- **AND** the reply tells the agent once to tell the person if the note now holds the observation twice

#### Scenario: An explicit-key save runs again within its retry window

- **WHEN** a save sent with an idempotency key ends with an unknown effect, and it is not read-first
- **AND** the same key and arguments arrive 2 hours later
- **THEN** the call runs as a new save

#### Scenario: A save whose claim still runs is not sent twice

- **WHEN** an open receipt's replay ends with an unknown effect while its claim still runs in another process
- **AND** the same call arrives
- **THEN** no second write runs
- **AND** the reply says that the save is not confirmed yet

#### Scenario: An identical edit after a landing writes nothing

- **WHEN** a Records edit lands but ends with an unknown effect, and its target check cannot read the row
- **AND** the same call arrives
- **THEN** its version guard refuses it with `committed: false`
- **AND** the row holds the edit once

### Requirement: The idempotency claim of an unknown save holds only while a row holds the save

When no current store token decides a claim and an identical call of a save that the intake can keep meets its unknown claim, the claim SHALL end and the call SHALL run, unless a row of that call in the claim's client registration holds it: a read-first save within its window, a save applied within the call's retry window from its settlement, or a claim that may still commit. A call that the intake cannot keep SHALL keep its fail-closed claim.

#### Scenario: A kept save whose outcome is unknown runs again

- **WHEN** an interactive covered save ends `MUTATION_OUTCOME_UNKNOWN` and its row is kept
- **AND** the same call arrives
- **THEN** the call commits once
- **AND** the kept row leaves the notice

#### Scenario: An open receipt that replayed through its call's identity runs again

- **WHEN** an open receipt's replay through the call's own identity ends with an unknown effect, and its claim has ended
- **AND** the same call arrives
- **THEN** the call commits once

#### Scenario: An earlier release's kept save whose claim was left running runs again

- **WHEN** an upgraded store holds a kept observation that an earlier release left with an unknown outcome
- **AND** its claim was left running with its owner released
- **AND** the same login sends the same call
- **THEN** the call commits once
- **AND** the kept row leaves the notice

#### Scenario: A save that could not be kept runs again

- **WHEN** a covered append ends `MUTATION_OUTCOME_UNKNOWN` and the intake could not write its row
- **AND** the same call arrives
- **THEN** the call runs as a new save
- **AND** the reply tells the agent once to tell the person if the target now holds the entry twice

#### Scenario: A save settled as landed answers as saved

- **WHEN** the agent settled a kept save whose outcome was unknown as `landed`
- **AND** the same call arrives within the call's retry window from that settlement
- **THEN** no write runs and the reply says that it is saved

#### Scenario: A save settled as landed runs again after the window

- **WHEN** the agent settled a kept append whose outcome was unknown as `landed`
- **AND** the same call arrives after the call's retry window from that settlement
- **THEN** the call runs as a new save
- **AND** the reply does not say that the target may now hold the entry twice

#### Scenario: A landed save runs again after its row is removed

- **WHEN** the agent settled a kept save whose outcome was unknown as `landed`
- **AND** the intake removed the applied row seven days later
- **AND** the same call then arrives
- **THEN** the call runs as a new save

#### Scenario: A dismissal ends the claim

- **WHEN** the person dismissed a kept save whose outcome was unknown, which an earlier release left
- **AND** the same call arrives
- **THEN** the call runs as a new save
- **AND** the notice does not name the dismissed save again

#### Scenario: A superseded save from an earlier release runs again

- **WHEN** an upgraded store holds a kept edit that an earlier release left with an unknown outcome
- **AND** the agent settled it as `superseded`
- **AND** the same login sends the same call
- **THEN** the call commits once

#### Scenario: A save that ends unknown again is named again

- **WHEN** the agent settled a save whose outcome was unknown as `superseded`
- **AND** the same call runs and ends `MUTATION_OUTCOME_UNKNOWN` again
- **THEN** the notice names the new not-confirmed save
- **AND** the superseded save stays out of the notice

#### Scenario: A call that the intake cannot keep keeps its unknown claim

- **WHEN** a mutation that the intake cannot keep ends with an unknown outcome
- **AND** the same call arrives
- **THEN** the reply is `MUTATION_OUTCOME_UNKNOWN` and no write runs

### Requirement: A save whose target may have changed is not sent again

A save whose effect is unknown SHALL be read-first when a later save of any scope wrote its target, or when it is an update whose call states no exact version or that an earlier release left. Its line and first reply, kept or not, SHALL tell the agent to read the target and tell the person, never to resend on its own. For the call's retry window from the mark, 600 s for an implicit key and 24 h for an explicit one, an identical call SHALL run nothing unless the save was settled as superseded.

#### Scenario: A later value is not overwritten

- **WHEN** a queued save that sets a record's status to done ends with an unknown effect
- **AND** a later save of another login sets that record's status to blocked and applies
- **AND** the same done call arrives within its retry window
- **THEN** no write runs and the status stays blocked
- **AND** the reply tells the agent to read the record and to tell the person what it holds now
- **AND** it tells the agent to end the reply when it sent the save in this conversation, and to settle the save as superseded and send the change once only after the person asks for it
- **AND** the save notice names the done save without a step that sends it again

#### Scenario: An edit by reference that states no version is read-first

- **WHEN** an observation edit that names its unit by a reference, with no fingerprint, revision or page id, ends with an unknown effect
- **THEN** its line tells the agent to read the note and to tell the person what it holds now
- **AND** it does not say to send the edit again
- **AND** an identical call within its retry window runs nothing

#### Scenario: An edit by versioned unit id keeps its resend step

- **WHEN** an observation edit that names its unit by a versioned unit id ends with an unknown effect
- **AND** no later save wrote its target
- **THEN** its line says to read the note once, to settle the edit as `landed` if it is there, and to send the same call again if it is not

#### Scenario: An earlier release's unknown edit is read-first

- **WHEN** an upgraded store holds a queued or kept edit that an earlier release left with an unknown effect
- **THEN** its line tells the agent to read the target and to tell the person what it holds now
- **AND** it does not say to send the edit again

#### Scenario: A read-first save runs again after its window

- **WHEN** a save became read-first longer ago than the call's retry window
- **AND** the same call arrives
- **THEN** the call runs as a new save

#### Scenario: A read-first save that could not be kept is not sent again

- **WHEN** a `replace_memory` call ends with an unknown effect
- **AND** the intake could not keep its row
- **THEN** its first reply tells the agent to read the note and to tell the person what it holds now
- **AND** it does not say to send the call again on the agent's own
- **AND** it names no settlement and no step that sends the change again

### Requirement: An agent closes a read-first save as superseded

The agent SHALL tell the person what the target holds before it settles a read-first save. The service SHALL settle a read-first save as `superseded` with a reason in the same call on personal and Cloud installs. It SHALL keep the save and its arguments in owner review, remove it from the notice and `unsettled_writes`, and refuse redeem. It SHALL leave vault content intact. Other saves SHALL receive the next step for their state.

#### Scenario: A save that the person no longer wants leaves the notice

- **WHEN** a read-first save's target holds a later value
- **AND** the agent tells the person what the target holds
- **AND** the person says in a new message to drop the change
- **AND** the agent settles the save as `superseded` with a reason
- **THEN** the save leaves the notice and `unsettled_writes`
- **AND** it keeps its arguments and stays readable by its reference
- **AND** no write runs and no confirmation link is issued
- **AND** `review.redeem_save` on its reference is refused

#### Scenario: A change that the person asks for again runs

- **WHEN** the agent reads the target of an absent read-first save that it sent in this conversation
- **AND** it tells the person what the target holds and ends its reply
- **AND** the person asks for the change again in their next message
- **AND** the agent settles the earlier save as `superseded` and sends the identical call within the retry window
- **THEN** the call runs as a new save

#### Scenario: A Cloud agent closes a read-first save

- **WHEN** the Cloud switch is off and the person's new message asks again or says to drop a read-first change
- **AND** the agent settles the earlier save as `superseded` with a reason
- **THEN** the save leaves `unsettled_writes`

#### Scenario: An agent leaves a read-first save open while its earlier claim can still write

- **WHEN** an earlier claim may still write and the agent tries to settle the save
- **THEN** the service leaves the save open and says the outcome is unconfirmed
- **AND** an identical call runs nothing while that claim remains open

#### Scenario: An earlier release's edit is classified before it is superseded

- **WHEN** an upgraded store holds a kept edit that an earlier release left with an unknown effect, and no pass has classified it yet
- **AND** the agent settles it as `superseded` with a reason
- **THEN** the save is classified read-first and settled as superseded in the same call
- **AND** it leaves the notice

#### Scenario: A save that is not read-first gets the plain next step

- **WHEN** the agent settles an unknown observation that is not read-first as `superseded`
- **THEN** the save is unchanged and stays named
- **AND** the reply says to read the note once, to settle the save as `landed` if it is there, and to send the same call again if it is not
- **AND** it carries no retry

### Requirement: The person's request decides a read-first save

When a read-first change is absent, the agent SHALL tell the person what the target holds. For a save that it sent in this conversation, it SHALL end the reply and let the person's next message decide. For a save that an earlier conversation left, the person's current request SHALL decide. The agent SHALL settle the earlier save as `superseded` first and send the change once only when asked. A save that no row keeps SHALL end the reply after the read, with no settlement and no resend step.

#### Scenario: An agent does not resend its own save in the reply that reads the target

- **WHEN** the agent sent a save in this conversation and it ends with an unknown effect
- **AND** the read-first line tells it to read the target, and the change is absent
- **THEN** the line tells the agent to tell the person what the target says now and to end the reply
- **AND** it tells the agent to leave any kept copy of the change for review

#### Scenario: A save left by an earlier conversation follows the current request

- **WHEN** a read-first save is left by an earlier conversation and its change is absent from the target
- **AND** the person's current request asks for that change
- **THEN** the agent settles the earlier save as `superseded` first
- **AND** it then sends the change once
- **AND** the target holds the change, whatever another login set in between, as any ordinary write of that request does

#### Scenario: A save left by an earlier conversation that the person drops

- **WHEN** a read-first save is left by an earlier conversation and its change is absent from the target
- **AND** the person's current request says to drop the change
- **THEN** the agent settles the earlier save as `superseded` and sends nothing

### Requirement: An identical call from another sign-in is answered by the earlier save's state

When the newest retained save under a call's original identity belongs to another login, or the caller may not read its receipt, the intake SHALL answer from that save's state, without its reference or arguments. A queued save whose login is valid or unknown, a save being applied and an applied save within its retry window SHALL run nothing, and the reply SHALL say which. Only a caller of the same client registration that may read stored details SHALL receive the stored outcome.

#### Scenario: An earlier sign-in's save is still queued

- **WHEN** a save of one sign-in is queued and that sign-in's login is still valid
- **AND** a later sign-in of the same client sends the same call
- **THEN** no write runs and only one commit results
- **AND** the reply says that an identical save is queued, so this call did not send it again
- **AND** the reply names no reference and carries no retry

#### Scenario: An earlier sign-in's save landed

- **WHEN** a save of one sign-in applied within its retry window
- **AND** a later sign-in of the same client that may read stored details sends the same call
- **THEN** no write runs
- **AND** the reply says that it is saved and carries the save's outcome without its reference

#### Scenario: A restricted sign-in learns the state alone

- **WHEN** a save of one sign-in applied
- **AND** a later sign-in with a connector restriction sends the same call
- **THEN** no write runs
- **AND** the reply says that it is saved and carries no stored outcome

### Requirement: An identical call from another sign-in runs when the earlier save did not land

A refusal with `committed: false`, a save that gave up with its effect proved, an unknown save that is not read-first or whose read-first window has ended, and a queued save whose login has ended SHALL let an identical call from another sign-in run as a new save under the caller's own login. A queued save whose login has ended and whose commit was never reached SHALL first end refused, as its replay would end it.

#### Scenario: An earlier sign-in's save was refused

- **WHEN** a queued save failed with `INTAKE_LOGIN_REVOKED` because its sign-in ended
- **AND** a later sign-in of the same client that may read stored details sends the same call within the retry window
- **THEN** the call runs and applies under the later sign-in
- **AND** the refused save leaves the notice

#### Scenario: An earlier sign-in's queued save cannot run

- **WHEN** a save of one sign-in is queued, its commit was never reached and that sign-in's login has ended
- **AND** a later sign-in of the same client that may read stored details sends the same call
- **THEN** the earlier save ends refused because its login ended
- **AND** the call runs and applies under the later sign-in
- **AND** only one commit results and the refused save leaves the notice

#### Scenario: An earlier sign-in's save is not confirmed

- **WHEN** a queued observation of one sign-in ended with an unknown effect
- **AND** a later sign-in of the same client that may read stored details sends the same call
- **THEN** the call runs and applies under the later sign-in
- **AND** the earlier save leaves the notice

#### Scenario: An older applied receipt still protects its sender from a duplicate

- **GIVEN** a sender's applied save is within its retry window
- **AND** the newest retained attempt of the same identity was refused under another sign-in
- **WHEN** the original sender resends the save
- **THEN** the sender receives its own applied receipt
- **AND** the call writes nothing

### Requirement: Evidence settles an unresolved effect before it is named

The intake SHALL check both claims before the bounded target check. An open claim, partial result or refusal takes precedence. Otherwise a matching target SHALL settle the save as applied and inferred. A definite claim outcome SHALL settle the save as replay would. A matching resend SHALL check the claims first. The sweep SHALL check at most 64 rows per pass and SHALL never run a save.

#### Scenario: A queued update whose fields match ends applied

- **WHEN** a queued Records update's replay ends with an unknown effect
- **AND** the row holds every value that the update sent
- **AND** neither claim is open or records a partial result or a refusal
- **THEN** the save ends applied and marked inferred
- **AND** no notice names it

#### Scenario: An open claim keeps a matching target from settling a queued save

- **WHEN** a queued replay ends with an unknown effect while an earlier claim may still write
- **AND** the target already holds the value sent by the queued save
- **THEN** the save stays unresolved until the claim records a definite outcome
- **AND** an identical resend runs nothing

#### Scenario: The target check runs out of time

- **WHEN** the target check reaches its deadline before it can verify a queued save
- **THEN** the drainer records the effect as unknown
- **AND** it continues with the remaining queue

#### Scenario: A claim that completes later settles the save

- **WHEN** an open receipt's replay ends with an unknown effect while its claim still runs in another process
- **AND** that claim then completes
- **THEN** the next sweep pass ends the save applied, or `SAVE_INCOMPLETE` naming the parts that it left out
- **AND** a matching resend before that pass gets the applied answer

#### Scenario: A give-up whose request still commits settles the save

- **WHEN** a queued save gives up at the end of the head wait while its replay's request still runs
- **AND** that request then commits
- **THEN** the next sweep pass ends the save applied
- **AND** a matching resend before that pass runs no second write

#### Scenario: A claim that stays unknown changes nothing

- **WHEN** the claim of such a save holds an unknown outcome
- **THEN** the sweep leaves the save as it is and runs nothing
- **AND** the sweep does not read that claim again

### Requirement: Unknown saves that an earlier release left are classified and get the same evidence

The service SHALL classify each unresolved save that an earlier release left, queued or kept, as read-first or not. It SHALL give each such queued save that holds its arguments its call digest, its target key and one target check. A background step SHALL do this, at most 64 saves and 16 MiB of stored arguments in one pass, and SHALL never run a save. Until a save is classified, its line SHALL be the read-first line, and an identical call or a `superseded` settlement SHALL classify it first.

#### Scenario: An earlier release's unknown edit whose fields match ends applied

- **WHEN** an upgraded store holds a queued Records edit that an earlier release left with an unknown effect
- **AND** the row holds every value that the edit sent
- **THEN** a background pass ends the save applied and marked inferred
- **AND** no notice names it

#### Scenario: An earlier release's unknown observation closes when its call lands

- **WHEN** an upgraded store holds a queued observation that an earlier release left with an unknown effect
- **AND** a background pass has classified it and recorded its call
- **AND** the same call then runs and applies
- **THEN** the notice names the save no longer

### Requirement: An agent settles a save that it found landed

An agent SHALL settle a save whose effect is unknown as `landed`, through `decide_review_item` with its reference and a reason, when it reads the target and finds the save there. The settlement SHALL complete at once, on a personal install and on a Cloud cell, and SHALL write nothing to the vault. The save SHALL end applied, marked inferred, keep its arguments and leave the notice. The caller SHALL reach the save as it reaches one to dismiss.

#### Scenario: An agent settles a queued save that it found

- **WHEN** a queued observation ends with an unknown effect
- **AND** the agent reads the note, finds the observation and settles the save as `landed` with a reason
- **THEN** the save ends applied and marked inferred, and the notice names it no longer
- **AND** no confirmation link is issued and no write runs

#### Scenario: A Cloud agent settles a save that it found

- **WHEN** the Cloud switch is off and a Cloud save ends outcome unknown
- **AND** the agent settles it as `landed` with a reason
- **THEN** the save ends applied and marked inferred
- **AND** it leaves `unsettled_writes`

#### Scenario: A save whose outcome is known is not settled

- **WHEN** the agent settles a refused kept save as `landed`
- **THEN** the call is refused and the row is unchanged

### Requirement: A reply that runs nothing puts the read first

A reply to a call that runs nothing because of an earlier identical save, and the first reply of a save whose effect is unknown, SHALL say first what the agent reads or tells the person. It SHALL carry no retry delay and no retry of the same call. Its first sentence SHALL name no command or error code. The code, and a reference that the caller may read, SHALL be in diagnostics.

#### Scenario: An answer that runs nothing carries no retry

- **WHEN** a call runs nothing because an identical save is queued or is read-first
- **THEN** the reply carries no `retry_after_ms` and no retry call
- **AND** its first sentence names no command and no error code

#### Scenario: The first unknown reply gives one check

- **WHEN** a covered save ends `MUTATION_OUTCOME_UNKNOWN`, its row is kept, and it is not read-first
- **THEN** the reply says to read the target once, to settle the save as `landed` if it is there, and to send the same call again if it is not
- **AND** it carries no retry call
- **AND** it does not say that every identical retry fails

## MODIFIED Requirements

### Requirement: The originating login owns connector receipt disclosure

Only the originating owner account, client and login or local administrative recovery SHALL see a signed personal receipt. The issuer SHALL verify the login before connector release, except for a new save's reference in its acceptance reply. Missing and out-of-scope receipts SHALL look identical. Lists, counts and `unsettled_writes` SHALL apply the same rule, except that each verified owner login gets the count alone of other logins' failed saves.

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
- **THEN** the service answers with the earlier save's state, or runs the call as a new save, as "An identical call from another sign-in is answered by the earlier save's state" and "An identical call from another sign-in runs when the earlier save did not land" say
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
- **AND** a resend using the same original identity runs no new write while the earlier save is open or its confirmed outcome is within its retry window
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

On a matching resend, the intake SHALL keep the claim of an open save and of a confirmed outcome within its retry window. A save whose effect is unknown SHALL keep a claim only as "An identical call runs again once a save's unknown outcome is recorded" says. Turning acceptance off SHALL preserve existing claims. Only current receipt authority SHALL obtain the reference. The same identity with a different payload SHALL remain a different save.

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
- **AND** a later save wrote its target
- **AND** after restart the originating login resends the same call within its retry window
- **THEN** the reply names the original receipt and says that the save is not confirmed and that its target may have changed
- **AND** the service does not execute a new write

#### Scenario: A resend after an unresolved effect runs once

- **WHEN** a queued observation fails with `MUTATION_OUTCOME_UNKNOWN`
- **AND** no claim of it may still commit
- **AND** after restart the originating login resends the same call
- **THEN** the call runs as a new save, and its reply leads with that save's own outcome
- **AND** the earlier receipt closes when the new save applies

#### Scenario: A save commits before cleanup fails

- **WHEN** the canonical writer confirms a commit with a cleanup failure
- **THEN** the originating login can recover the same receipt with the commit confirmed and the failure reason
- **AND** the intake does not execute the save again

#### Scenario: An older release created two receipts

- **WHEN** more than one retained terminal receipt matches the originating login's resend
- **THEN** the service returns the latest matching receipt eligible for retry
- **AND** when the owner dismisses that receipt, a resend can find the surviving receipt before and after restart

### Requirement: A resend of a save that gave up with its effect proved queues it again

The resend rule: the sender's resend SHALL queue a failed save again only when it gave up at the end of the head wait with its effect proved: no attempt reached its commit, or the last attempt of a partly stored batch proved each file's outcome. It SHALL queue it under the same reference at the tail of the queue, until the owner dismisses it, unless an identical save applied within its retry window. A definite refusal SHALL return its failed receipt and run nothing within its retry window.

#### Scenario: A resend after a give-up queues the same save again

- **WHEN** a save gave up at the head of the queue and no attempt reached its commit
- **AND** the caller sends the same save again, even after its retry window has passed
- **THEN** the resend returns the same reference as queued
- **AND** the save is applied once the dependency is available again
- **AND** a resend of a gave-up save whose commit is unknown runs as a new save once no claim of it may still commit, as "An identical call runs again once a save's unknown outcome is recorded" says
- **AND** a resend of a save that was refused returns its failed receipt and runs no write within its retry window

#### Scenario: A resent give-up queues behind later saves

- **WHEN** a save gave up at the head of the queue with no attempt reaching its commit
- **AND** another save was accepted after the give-up and is still queued
- **AND** the caller sends the gave-up save again
- **THEN** the save behind which it queues is applied first, and the resent save after it

#### Scenario: A later sign-in sends a gave-up save again

- **WHEN** a save of one sign-in gave up at the head of the queue and no attempt reached its commit
- **AND** a later sign-in of the same client sends the same save
- **THEN** the call runs as a new save under the later sign-in
- **AND** when the later sign-in may read stored details, the gave-up save closes when the new save applies

#### Scenario: A give-up whose identical save landed is not queued again

- **WHEN** a later sign-in's identical save landed after an earlier sign-in's save gave up
- **AND** the earlier sign-in sends the same save again within the retry window
- **THEN** no write runs and only one commit results
- **AND** the reply says that it is saved
- **AND** the gave-up save is not queued again

### Requirement: A named failure clears only by its own call, a redeem, a settlement or the person

A queued failure SHALL leave the notice when its own call runs again, applies, and its settlement write completes, and otherwise only when the person dismisses it. The clearing call may come from any scope of the same client registration whose caller may read stored details. A later save to the same target SHALL NOT clear it. A caller that may not read stored details SHALL clear only its own scope. A not-confirmed save SHALL also leave when evidence or a settlement ends it.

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
- **AND** its line names no resend

#### Scenario: A not-confirmed save closes when its own call lands

- **WHEN** a save of one sign-in ended not confirmed
- **AND** a sign-in of the same client that may read stored details runs the same call and it applies
- **THEN** the notice names the not-confirmed save no longer
- **AND** when the save adds content, the reply that applied the call tells the agent once to tell the person if the target now holds it twice

#### Scenario: A not-confirmed save closes when the agent finds it

- **WHEN** the agent settles a not-confirmed save as `landed`
- **THEN** the notice names it no longer

#### Scenario: A read-first save closes when the agent supersedes it

- **WHEN** the agent settles a read-first save as `superseded`
- **THEN** the notice names it no longer

### Requirement: A named line says only what the agent can do with that save

The first sentence of a named line SHALL be what the agent tells the person. What follows SHALL address the agent and may name a tool. The public remediation SHALL be quoted as written. No error code or raw refusal text SHALL appear. When a later save wrote the same target, the line SHALL carry the read-and-check step instead of "correct it and send it again". A not-confirmed line SHALL give one read of the target, then a `landed` settlement or the same call; a read-first one, no resend.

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

#### Scenario: A not-confirmed save names one check

- **WHEN** a queued or kept save is not confirmed and is not read-first
- **THEN** its line says to read its target once, to settle it as `landed` when the target holds it, and to send the same call again, unchanged, when it does not
- **AND** it names no command
- **AND** a prepared dismissal still says that the outcome is not known, not that the save did not save

#### Scenario: A read-first save names the person's route

- **WHEN** a not-confirmed save is read-first
- **THEN** its line says not to send it again on the agent's own and to tell the person what the target holds now
- **AND** it says to settle it as `landed` if the target holds it
- **AND** if the change is absent and the agent sent the save in this conversation, it says to end the reply and let the person's next message decide
- **AND** the agent supersedes the earlier save when the person asks for the change again or says to drop it, and sends the change once only if asked
- **AND** for a save that an earlier conversation left, the person's current request decides, with no earlier pause

#### Scenario: An untitled save is named by its file name

- **WHEN** a save with no title targets a note in a folder
- **THEN** its line names the note by its file name, not by its vault path

### Requirement: The review reads and dismisses every save that the notice names

A caller SHALL read, and prepare the dismissal of, every save that the notice names to it: its own failed or kept saves, a failed queued save included, and a failed or kept save of another sign-in of its client registration when it may read stored details. A caller that may not, and another registration, SHALL get `QUEUED_WRITE_NOT_FOUND`. A failed queued save SHALL take a dismissal only, or a `landed` or `superseded` settlement when its effect is unknown.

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

### Requirement: An unknown outcome is checked, then kept for the owner

`MUTATION_OUTCOME_UNKNOWN` SHALL first take the target check of the operation's effect kind. A match SHALL settle the row as applied and keep its arguments. A create whose target is missing within the sweep window SHALL be `failed` with `committed: false`. Every other case SHALL be a `failed` row marked outcome unknown, with its arguments and its claim's key, that no redeem runs. Its reply SHALL lead with "Not confirmed:", name the title and give the agent one check.

#### Scenario: An unknown edit whose fields match settles as applied

- **WHEN** a covered edit ends with `MUTATION_OUTCOME_UNKNOWN` at the seam
- **AND** every field it sent holds exactly the sent value
- **THEN** the row is applied, marked inferred, and keeps its arguments

#### Scenario: An unknown append asks for one check

- **WHEN** a covered append ends with `MUTATION_OUTCOME_UNKNOWN`
- **AND** its target does not hold the exact appended entry
- **THEN** the reply leads with "Not confirmed:" and names the title
- **AND** it tells the agent to read the target once, to settle the save as `landed` if it is there, and to send the same call again if it is not
- **AND** the intake holds a `failed` row marked outcome unknown with the full arguments
- **AND** `review.redeem_save` on its reference is refused and names that check

### Requirement: An agent prepares the owner's settlement or dismissal

Through `decide_review_item`, an agent SHALL prepare the decision `settle` with the outcome `not_landed` for a row marked outcome unknown, or `dismiss` for a kept or failed row, with its reason. Preparing SHALL change nothing else. The reply SHALL give a sentence for the person and a confirmation link bound to the row, its version and the decision, single-use and valid for 24 hours. A Cloud cell SHALL refuse a prepare until its switch is on. `landed` and `superseded` SHALL complete at once.

#### Scenario: An agent prepares a settlement

- **WHEN** the agent sends `decide_review_item` with `settle`, `not_landed` and a reason for a row marked outcome unknown
- **THEN** the reply gives a sentence for the person and a confirmation link
- **AND** the row is still marked outcome unknown

#### Scenario: An agent prepares a dismissal

- **WHEN** the agent sends `decide_review_item` with `dismiss` and a reason for a kept row
- **THEN** the reply gives a sentence for the person and a confirmation link
- **AND** the row still holds its arguments

### Requirement: Only the person completes a settlement or dismissal

No MCP tool, REST command or bearer credential SHALL complete a decision, except the agent's `landed` and `superseded` settlements. A personal service SHALL complete it on a page that needs a fresh owner browser sign-in and a form post bound to it, and the page SHALL show agent-written and stored values as escaped text. A Cloud cell SHALL complete it only with a gateway confirmation assertion for that row, version and decision. A local install SHALL also offer the `evermatter intake` commands.

#### Scenario: An agent cannot complete a decision

- **WHEN** a caller posts to the confirmation route with an MCP token or a REST key and no browser sign-in
- **THEN** the route refuses the call
- **AND** the row is unchanged

#### Scenario: The person confirms that the save did not land

- **WHEN** the person signs in on the confirmation page and confirms `not_landed` for a row that holds its arguments
- **THEN** the row is `failed` with `committed: false`
- **AND** `review.redeem_save` on its reference runs the save

#### Scenario: The owner settles a save as landed on the local install

- **WHEN** the owner runs `evermatter intake settle <ref> --landed` for a row marked outcome unknown
- **THEN** the row closes as applied and holds no arguments

#### Scenario: The person confirms a dismissal

- **WHEN** the person confirms a prepared `dismiss` for a row that pins a file
- **THEN** the row is gone and the pinned file is released

#### Scenario: Agent-written text shows as text

- **WHEN** the agent's reason or a stored argument holds markup or a script
- **THEN** the confirmation page shows it as plain text and runs nothing

#### Scenario: A stale link does nothing

- **WHEN** the person opens a link after it was used, after it expired, or after the row changed
- **THEN** the page refuses it and the row is unchanged

#### Scenario: A Cloud cell waits for the gateway's assertion

- **WHEN** a Cloud cell receives a completion without a gateway confirmation assertion for that row
- **THEN** the cell refuses it

### Requirement: A Cloud cell keeps inputs while the person's parts wait for the gateway

A Cloud cell SHALL keep refused saves, redeem them through their reference and supersede them, within the scope and cell caps. It SHALL give a busy save the answer budget and the busy refusal. One Cloud switch SHALL hold the notice, the snapshot checks before the save runs, and the person's settling and dismissing, off until the gateway confirmation assertion exists. While off, no Cloud reply SHALL promise settlement in Cloud Home or name a local command.

#### Scenario: A refusal on a Cloud cell is kept and redeemable

- **WHEN** a Cloud cell refuses a covered save because one value has the wrong type
- **THEN** the reply names the kept reference and the complete `review.redeem_save` call
- **AND** a redeem with the corrected value commits once

#### Scenario: A corrected save on a Cloud cell supersedes the kept row

- **WHEN** a Cloud login's save was kept
- **AND** a later save of that login to the same target commits
- **THEN** the kept row is superseded and leaves `unsettled_writes`

#### Scenario: A Cloud scope at its cap keeps nothing new

- **WHEN** a Cloud scope holds as many kept rows as its row cap allows
- **AND** the cell refuses another covered save of that scope
- **THEN** the reply says that the input was not kept, and why

#### Scenario: Stranded Cloud rows can fill the cell

- **WHEN** the Cloud switch is off and the rows of stranded scopes fill the cell total
- **AND** the cell refuses a covered save of any scope
- **THEN** the reply says that the input was not kept and names the cell cap
- **AND** the stranded rows stay until the switch is on and the owner dismisses them

#### Scenario: A busy Cloud save gets the busy refusal

- **WHEN** the Cloud switch is off, the synchronous answer is on and a store hold lasts longer than W
- **AND** a Cloud login sends an eligible keyed save
- **THEN** the reply is the busy refusal and the input is kept
- **AND** the reply carries no queued receipt and no notice

#### Scenario: A Cloud read carries no notice

- **WHEN** the Cloud switch is off and a Cloud login has a failed save
- **THEN** its reads carry no `save_notice`

#### Scenario: A Cloud cell refuses a prepare while its switch is off

- **WHEN** the Cloud switch is off and an agent sends `decide_review_item` with `settle` and `not_landed`, or with `dismiss`, for a Cloud row
- **THEN** the call is refused and the row is unchanged
- **AND** the refusal names no review in Cloud Home and no local command

#### Scenario: An outcome-unknown Cloud row asks for one check

- **WHEN** the Cloud switch is off and a Cloud save ends outcome unknown, and it is not read-first
- **THEN** the reply tells the agent to read the target once, to settle the save as `landed` if it is there, and to send the same call again if it is not
- **AND** it names no review in Cloud Home and no local command
- **AND** the row leaves `unsettled_writes` when it is settled as `landed` or its own call lands

#### Scenario: A Cloud edit sent as JSON text with its version binds that version

- **WHEN** the Cloud switch is off and a Cloud login sends `edit_record` with `record` set to the text `{"record_id": ..., "item_version": ...}`
- **AND** no other save changed the row after that version
- **THEN** the edit commits on that version of the row

### Requirement: The unsettled block names how to clear a failed save

Each `unsettled_writes` entry SHALL say how it clears. A `kept` row, or a `failed` one with `committed: false`, SHALL name its `review.redeem_save` call, leaving a key-only edit's `record` or `plan_item` override to fill, or with no arguments ask for one resend. An outcome-unknown row SHALL ask for one read of its target, then its `landed` settlement or the same call again. A personal install SHALL name `evermatter intake dismiss <ref>`. A Cloud cell SHALL name no local command.

#### Scenario: A login with a failed save learns how it is cleared

- **WHEN** a login's queued edit has failed with `committed: false` on a personal install
- **THEN** that login's replies name the `review.redeem_save` call for it
- **AND** they name `evermatter intake dismiss <ref>` on the machine that hosts the vault

#### Scenario: A key-only edit's entry leaves its row id to fill

- **WHEN** a login's kept `edit_record` named its row by a record id
- **THEN** that login's replies name its `review.redeem_save` call with the `record` override left to fill
- **AND** they say where the row's current `id` is

#### Scenario: A row stored without arguments asks for the save again

- **WHEN** a login's outcome-unknown row was written without arguments at a full cap, and the owner settled it as `not_landed`
- **THEN** that login's replies say that the input was not kept, ask the agent to send the save again once and say that the entry closes when it lands
- **AND** they name no `review.redeem_save` call for it

#### Scenario: A row with an unknown outcome names one check

- **WHEN** a login's save is marked outcome unknown and is not read-first
- **THEN** that login's replies tell the agent to read the target once, then to settle it as `landed` or send the same call again
- **AND** they name no `review.redeem_save` call for it

#### Scenario: A read-first row names the person's route

- **WHEN** a login's save whose outcome is unknown is read-first
- **THEN** that login's replies tell the agent not to send it again on its own and to tell the person what the target holds now
- **AND** they name its `landed` and `superseded` settlements
- **AND** they say to send the change once only if the person's request asks for it, after the agent settles the earlier save as `superseded`

#### Scenario: A Cloud login is sent to redeem, not to a local command

- **WHEN** the Cloud switch is off and a Cloud login has a kept save
- **THEN** its replies name the `review.redeem_save` call for it
- **AND** they name no local command and no review in Cloud Home

#### Scenario: A Cloud row with an unknown outcome names the same check

- **WHEN** the Cloud switch is off and a Cloud login's save is marked outcome unknown
- **THEN** its replies list the save as not confirmed and give the same check, or the read-first route
- **AND** they name no local command and no review in Cloud Home
