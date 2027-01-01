## ADDED Requirements

### Requirement: A routine collection create keeps the admitted tenure

This narrows the bootstrap sentence of "Collection store snapshots are consistent and portable", which holds checkout until initial publication is durable. A routine collection create SHALL keep the admitted tenure. A create is routine when its intent kind is `create`, the fence is enrolled, the intent records its expected marker, it supersedes no store, and it runs in the admitted store instance. Every other create SHALL keep the bootstrap state.

#### Scenario: A routine create leaves the tenure admitted

- **WHEN** a routine create commits its collection and its intent
- **THEN** the tenure stays admitted, and its head reporting and renewal go on

#### Scenario: A non-routine create keeps the bootstrap state

- **WHEN** a create enrols the first store, supersedes a store, or starts a new store instance or lineage
- **THEN** the token-bound bootstrap state holds ordinary checkout until its initial publication is durable, as before

### Requirement: Only the pending collection waits for its create

While a routine create is pending, other writes and reads, title lookups included, SHALL go on. Requests for the new collection and another create SHALL refuse with the code of what the create waits for: `COLLECTION_STORE_BUSY` while a copy can finish, `COLLECTION_STORE_PUBLICATION_HELD` while kept entries hold publication, or the failed cutover's code. The create's answer SHALL name that code and cause. A served import, an export and a migration SHALL refuse before they write.

#### Scenario: A reader cannot access the pending manifest

- **WHEN** a caller who cannot read the manifest requests the new collection
- **THEN** the service SHALL give the same answer as for a missing collection without disclosing publication state

#### Scenario: Other writes and reads go on while a create publishes

- **WHEN** a routine create is pending and its replica copy runs
- **THEN** an append to an existing collection and a page save each commit
- **AND** a title lookup that resolves a record of an existing collection answers
- **AND** a request for the new collection refuses with `COLLECTION_STORE_BUSY`, and no view file of it exists

#### Scenario: Kept entries make the new collection wait for the owner

- **WHEN** kept workspace entries hold publication while a routine create is pending
- **THEN** a request for the new collection refuses with `COLLECTION_STORE_PUBLICATION_HELD` and names the entries that the owner must delete
- **AND** other writes go on

#### Scenario: A failed cutover names its cause

- **WHEN** the cutover fails because the marker changed under the create
- **THEN** a request for the new collection refuses with `COLLECTION_STORE_MARKER_CONFLICT`, and the service logs the failure
- **AND** the cutover goes on once the marker is the create's expected marker again

#### Scenario: A second create waits for the first

- **WHEN** a create request with a different idempotency key arrives while a routine create is pending
- **THEN** it refuses before it writes, with the code that a request for the pending collection gets at that moment
- **AND** its text says that another collection is still being set up and that this call saved nothing
- **AND** the first create's intent is unchanged

#### Scenario: A pending create's answer names its collection's wait

- **WHEN** a routine create, or a resend of it, answers while its collection waits for a held publication or a failed cutover
- **THEN** its warning names the code and cause that a request for the new collection refuses with
- **AND** it says that the call need not be sent again, and it does not ask for a retry

#### Scenario: A failed cutover does not reach the next create

- **WHEN** a check after a cutover fails once the create's intent is gone, and a new routine create is then pending
- **THEN** a request for the new create's collection refuses with `COLLECTION_STORE_BUSY`, not with the earlier failure

#### Scenario: Another collection operation waits for the create

- **WHEN** a served import, an export or a migration starts while a routine create is pending
- **THEN** it refuses with its pending-operation code before it writes

#### Scenario: The owner can still narrow the slice

- **WHEN** the owner's narrowing rollback runs while a routine create is pending
- **THEN** it rechecks the create's fence and marker binding and disables the slice, as it does today
- **AND** the create waits until the owner enables the slice again

### Requirement: A create's replica copy runs outside the vault boundary

A create request SHALL make at most one publication attempt under the vault boundary. The attempt SHALL end once the vault's mutation timeout has passed since the request took the boundary, and the request SHALL skip it when that time has already passed. After it, the coalesced publisher SHALL copy outside the boundary and off the store thread, and SHALL start at once.

#### Scenario: A large store's create answers pending

- **WHEN** a routine create's attempt under the vault boundary cannot publish a covering replica within its deadline
- **THEN** the create answers `pending`, and the coalesced publisher starts its next copy at once
- **AND** the answer says that the create is committed and that the caller need not send it again

#### Scenario: A small store still finishes in its own request

- **WHEN** a routine create's attempt under the vault boundary publishes a covering replica within its deadline
- **THEN** the request cuts over and answers that the collection is created

#### Scenario: A late attempt is skipped

- **WHEN** the mutation timeout has already passed since the create request took the boundary, when its preparation ends
- **THEN** the request makes no publication attempt and answers `pending`

### Requirement: A resent pending create answers from indexed reads

When a create request carries the idempotency key of a pending routine create, the request SHALL find that intent with indexed reads before any chain walk. It SHALL make no publication attempt. It SHALL cut over when the installed replica covers the create, and otherwise answer `pending` at once.

#### Scenario: A resent create does not hold the vault

- **WHEN** a caller resends a pending create with the same idempotency key while its copy runs
- **THEN** the replay answers `pending` without a publication attempt or a chain walk, and writes to other collections do not wait for it

#### Scenario: A resent create finishes a covered create

- **WHEN** a caller resends a pending create after a covering replica is installed
- **THEN** the replay cuts over and answers that the collection is created

### Requirement: The marker names a new collection only at a covering replica

The marker SHALL name a routinely created collection only when all of these hold: the published head is in the live chain and at or after the create's transaction; the published epoch and intent digest match the live store; no publication is past its staging phase; and the installed replica hashes to the recorded digest. The store thread SHALL check the recorded facts before it takes the boundary. A cutover SHALL NOT copy the store, walk the chain from genesis, stop a copy or record divergence.

#### Scenario: The marker waits for a covering replica

- **WHEN** the coalesced publisher installs a replica whose head is at or after the create's transaction, with the current lease epoch and intent digest
- **THEN** the store thread cuts over: the marker names the new collection and the intent is cleared
- **AND** at the moment of the marker replacement, the installed replica contains the create's transaction
- **AND** the store thread's view pass then publishes the new collection's views

#### Scenario: A replica that does not cover the create leaves the marker unchanged

- **WHEN** the installed replica's head is before the create's transaction, or its lease epoch or intent digest differs from the live store's
- **THEN** the store thread leaves the marker without the new collection and takes no vault boundary
- **AND** a later covering publication lets the cutover go on

#### Scenario: A cutover does not disturb a copy in flight

- **WHEN** a covering replica is installed, a later write commits, and the next coalesced copy is in flight when the store thread cuts over
- **THEN** the cutover finishes or waits for its next check without stopping that copy
- **AND** no divergence is recorded

### Requirement: A pending create recovers from each crash point

This narrows the bootstrap sentence of "Collection store snapshots are consistent and portable" for a restart. A crash at any step of a routine create SHALL leave a marker that lacks the new collection, or a replica that carries it. A same-host restart SHALL re-admit the tenure before the create finishes, as the re-admission requirement allows. An adopter or a restore SHALL finish the create when the marker is the intent's expected or target marker, and otherwise refuse.

#### Scenario: A crash before a covering copy

- **WHEN** the service stops after the create's transaction commits and before any replica covers it
- **THEN** both the marker and the installed replica lack the new collection
- **AND** a restart on the same host whose copy succeeds or runs out of time re-admits the tenure, writes to other collections commit, and the store thread finishes the create
- **AND** a pending acknowledgement SHALL require a coordinator head covering the collection and its first row
- **AND** a restore under that coordinator SHALL refuse with `COLLECTION_STORE_SYNC_PENDING` until the replica covers the reported head

#### Scenario: The coordinator cannot confirm a pending save

- **WHEN** a create commits locally and, when the writer answers, the coordinator has not acknowledged a head at or after the create's transaction
- **THEN** the writer SHALL report the committed but uncertain outcome and preserve the original request identity for reconciliation
- **AND** no request, retry or sweep SHALL wait on the coordinator for that head: each SHALL check the head that the lease's own renewal last had acknowledged, and MAY only ask the renewer for an early renewal
- **AND** a create in a process that runs no renewer thread SHALL renew the lease once itself after the vault boundary ends, then check that head, so that its reply can confirm
- **AND** a local commit alone SHALL NOT settle a queued or redeemed save as applied
- **AND** the request's record SHALL name the create's store, commit sequence and head hash, under a state that a release since v0.217.0 reads as an unknown outcome
- **AND** a retry with the same identity, the redeem sweep and the queued-save sweep SHALL settle the save as stored only after the coordinator has acknowledged a head at or after the commit and the live store still holds that commit
- **AND** each sweep SHALL read such a record again on later passes until it settles, and records that stay owed SHALL NOT keep a sweep from older records
- **AND** every retry after the save settled, by a retry or by a sweep, SHALL return the request's receipt when the live store holds it

#### Scenario: The live store no longer holds an unreported create

- **WHEN** a restore or an adoption replaces the live store with a copy from before a create whose head was never reported, and the request is sent again with the same identity
- **THEN** the writer SHALL answer an unknown outcome that says the current store does not hold the save
- **AND** the writer SHALL NOT answer that the save is stored

#### Scenario: A crash during the outside copy

- **WHEN** the service stops while the coalesced publisher copies the replica
- **THEN** the previous installed replica and the marker are unchanged
- **AND** the copy leaves at most its own stage, which the next owner proves and retires, and an empty stage does not hold publication

#### Scenario: A crash after a covering replica, before the marker

- **WHEN** the service stops after a covering replica is installed and before the marker names the new collection
- **THEN** a restart on the same host re-admits the tenure and the store thread cuts over
- **AND** an adopter or a restore whose marker is the intent's expected marker adopts the replica, keeps the intent and finishes the create

#### Scenario: An adopter stops after installation but before reporting the head

- **WHEN** the installed instance still holds the same routine intent and the coordinator still names the previous instance
- **THEN** recovery requires a matching head, expected marker and proof that the installed lineage continues the verified replica
- **AND** recovery resumes publication before admission, including when the replica already carries the installed instance
- **AND** the store finishes the create without replacing the live store or losing the first row

#### Scenario: An adopter stops after moving the previous replica aside

- **WHEN** a routine create is pending and the replica name is absent between the two renames
- **THEN** recovery requires a ready publication for the installed adoption head and proof of the recorded predecessor
- **AND** the publisher verifies the workspace and displaced predecessor before installing the verified stage or restoring the predecessor
- **AND** takeover validates the resulting replica before admitting the store

#### Scenario: A crash during the marker replacement

- **WHEN** the service stops while it replaces the marker
- **THEN** the marker is either the previous marker or the new one, and never absent
- **AND** recovery goes on from the marker that it finds

#### Scenario: A crash after the marker, before the intent cleanup

- **WHEN** the service stops after the marker names the new collection and before the intent is cleared
- **THEN** the installed replica carries the new collection and the intent
- **AND** recovery verifies the covering publication, installed replica digest and compatibility floor before clearing the intent
- **AND** recovery verifies and flushes the installed marker and its directory before it clears the intent
- **AND** a failed flush leaves the intent available to retry
- **AND** an adopter keeps that intent through the restamp and clears it only after the same checks

#### Scenario: A replica with an unrelated marker still refuses

- **WHEN** an adopter or a restore finds a replica that carries a pending create, and the marker is neither the intent's expected marker nor its target
- **THEN** it refuses with `COLLECTION_STORE_SYNC_PENDING`

#### Scenario: A lost lease during the create

- **WHEN** the lease is lost while a routine create is pending
- **THEN** the copy stops at its next check once lease renewal clears the token, its stage stays for the next owner's recovery to prove, and the marker is unchanged
- **AND** the next owner finishes or refuses the create by the scenarios above

### Requirement: An adoption keeps a routine create's intent

When an adopter or a restore installs a replica that carries a routine create's intent and the marker is the intent's expected or target marker, the takeover SHALL keep the intent while it restamps the store. Its admission publication SHALL record the published head, epoch and intent digest again before admission. A visible target marker SHALL still require coverage and a successful directory flush before cleanup.

#### Scenario: An adopted store finishes the create

- **WHEN** an adopter installs a replica that carries a routine create's intent, and the marker is the intent's expected marker
- **THEN** the adopted store still holds the intent after the restamp, and the new collection is not admitted
- **AND** after admission, the store thread cuts over: the marker names the new collection and the intent is cleared

#### Scenario: An adoption at the target marker clears the intent

- **WHEN** an adopter installs a replica that carries a create's intent, and the marker is the intent's target
- **THEN** the adopter SHALL retain the routine intent until its own publication covers the create and it flushes the installed marker and directory

### Requirement: The coalesced replica copy ends only on a named event

The coalesced publisher SHALL NOT stop a copy at a fixed deadline of seconds. A copy SHALL end when it publishes, when lease renewal clears the token, when the service stops, when an orderly publication needs the vault alone, or at a runaway ceiling of minutes that the code names with the basis for its value. Every step of the copy, the private verification copy included, SHALL check for cancellation. A failed attempt SHALL NOT lengthen the next attempt's limit.

#### Scenario: A large store publishes on a loaded host

- **WHEN** a full copy of the store takes longer than the request's deadline but less than the runaway ceiling
- **THEN** the coalesced publisher installs the replica
- **AND** writes commit during the copy, apart from the brief witnessed steps under the vault boundary

#### Scenario: An orderly publication stops the outside copy

- **WHEN** an orderly publication in the same process waits for the vault alone while the coalesced publisher copies
- **THEN** the outside copy stops and retires its stage, and the orderly publication runs

#### Scenario: A stop ends the private verification copy

- **WHEN** the service stops while the publisher makes its private verification copy
- **THEN** that copy stops at its next check, without waiting for its deadline

### Requirement: A long replica copy does not close the reader gate

The coalesced publisher's copy SHALL register its read snapshot as a pinned read under one fixed holder label. While that pin is open, whatever its age, the store thread SHALL NOT attempt a truncating checkpoint, so a long copy never closes the reader gate to new reads. Passive checkpoints SHALL go on.

#### Scenario: Reads go on while a long copy holds its snapshot

- **WHEN** the write-ahead log passes its size limit while the coalesced publisher's copy holds its registered pin
- **THEN** new reads take their snapshots without a refusal, and the store thread copies frames passively
- **AND** a truncating checkpoint runs after the copy ends

### Requirement: An empty stage does not hold publication

This narrows the scenario "Interrupted replica publication is recoverable" of "Collection store snapshots are consistent and portable". A publication that holds the lease MAY remove a workspace's only entry when that entry is the stage that the workspace's own token names, and it is a regular file with one link and a blank or missing first page. Such a workspace SHALL NOT count as kept. Repeated stopped copies SHALL NOT leave workspaces that hold publication.

#### Scenario: A rolled-back stage is retired

- **WHEN** a copy stops before it writes and leaves its workspace with only its own empty stage
- **THEN** the next publication removes the stage and the workspace, and the workspace does not count towards the hold

#### Scenario: A half-written stage is retired

- **WHEN** a process is killed before its copy's commit, so that the lone stage starts with a blank page
- **THEN** the next publication removes the stage and the workspace, and the workspace does not count towards the hold

#### Scenario: Repeated stopped copies leave no kept workspace

- **WHEN** several coalesced copies stop part way through their fill while the lease holds
- **THEN** no workspace entry remains that holds publication, and the next copy starts

#### Scenario: A stage with content stays for the owner

- **WHEN** a workspace holds a stage with bytes that no proof covers, or more than one entry
- **THEN** the stage stays in place and counts as kept, as before

### Requirement: A same-instance re-admission does not wait for a copy that runs out of time

This narrows the bootstrap sentence of "Collection store snapshots are consistent and portable" for a same-instance re-admission. When its copy times out or is cancelled, the takeover SHALL confirm the lease, admit the tenure as for a held publication, and mark the publisher due. Both SHALL need a coordinator head for that instance. Any other copy failure, an adoption, a foreign lineage, a missing import original, divergence and lost custody SHALL still wait for durable publication.

#### Scenario: An interrupted restore lacks a recorded head for its instance

- **WHEN** the installed instance has no matching coordinator head and its first publication times out
- **THEN** the service SHALL wait for publication before admitting that instance

#### Scenario: A held publication without a recorded head still waits

- **WHEN** kept entries hold the publication of a same-instance re-admission whose instance has no matching coordinator head
- **THEN** the re-admission refuses with `COLLECTION_STORE_PUBLICATION_HELD` until the owner deletes the entries and a copy publishes

#### Scenario: A restart re-admits while the copy runs

- **WHEN** the service restarts in the same store instance with a recorded head for that instance and the replica copy reaches the admission attempt's time limit
- **THEN** the tenure is admitted, writes commit, and the coalesced publisher completes the copy later

#### Scenario: A copy that fails for another reason still waits

- **WHEN** a same-instance re-admission's copy fails with a file system error
- **THEN** the re-admission refuses with `COLLECTION_STORE_FLUSH_PENDING`

#### Scenario: A new tenure still waits for publication

- **WHEN** an adoption or a continuation of a foreign lineage cannot finish its replica copy
- **THEN** it refuses with `COLLECTION_STORE_FLUSH_PENDING` and ordinary checkout stays refused

#### Scenario: A replica that lacks an import original still waits

- **WHEN** a same-instance re-admission's copy stops at its time limit and the installed replica lacks an import original that the live store holds
- **THEN** the re-admission refuses until publication carries that original

### Requirement: A new collection's first row commits with its create

When `add_record` with `new_collection` creates a store collection, the create SHALL commit the row in its own transaction, so the row shares the collection's fate. Only a refusal before that commit SHALL refuse, with neither written. Every later outcome SHALL answer `pending` or committed for both, and `pending` SHALL carry the row's receipt. A resend with the same request identity SHALL answer the first call's outcome. A Markdown create SHALL name a row that it did not save as `unapplied`.

#### Scenario: A pending create keeps its first row

- **WHEN** `add_record` with `new_collection` creates a store collection, and the create answers `pending`
- **THEN** the row is committed in the create's transaction, and the call reports the collection and the row as committed and not to be sent again
- **AND** the answer carries the row's item key and version
- **AND** after the cutover, a read of the new collection returns the row once

#### Scenario: A create that is not routine refuses its first row

- **WHEN** `add_record` with `new_collection` reaches a create that the store admits but that is not routine, such as one on a tenure that has not admitted its store
- **THEN** the call refuses with `COLLECTION_STORE_BUSY` before the collection or the row commits
- **AND** the same call, sent again once the create is routine, creates the collection with its row

#### Scenario: A refused row leaves no collection

- **WHEN** the row fails a check that the append makes inside the create's transaction
- **THEN** neither the collection nor the row commits, and the call refuses with the row's code

#### Scenario: A failure after the commit answers for both

- **WHEN** a step after the create's commit fails, such as the create's recovery check or a preparation check
- **THEN** the call answers `pending` or committed for the collection and the row together, never a refusal that says nothing was written
- **AND** the store thread finishes the collection with the row

#### Scenario: The row shares the collection's fate

- **WHEN** the service restarts, or another host adopts the store, while the create is pending
- **THEN** the replica that finishes the create carries the row, and the finished collection holds it once
- **AND** a restore from a replica that predates the create holds neither the collection nor the row

#### Scenario: A resent call adds no second row

- **WHEN** the same call is sent again with the same request identity while the create is pending, or after its cutover
- **THEN** it answers `pending` while the create is pending, and the row's receipt after the cutover, where a plain append serves it
- **AND** the collection holds the row once
- **AND** a resend with the same request identity and a different original title, natural key or row refuses with `IDEMPOTENCY_KEY_REUSED`

#### Scenario: A Markdown collection names a row that it did not save

- **WHEN** `add_record` with `new_collection` creates a Markdown collection, and the append fails after the create
- **THEN** the call answers committed with `unapplied` naming the row, so it never reports the row as saved
