# busy-write-intake Specification

## Purpose

A save that the caller sent is never lost because the vault was busy. When the mutation boundary, a warm-up or the collection store keeps an eligible save from running, the serving process stores the save durably, returns a `queued` receipt and applies the save once, in arrival order, after the hold ends. A queued save that fails stays visible with its arguments and its refusal.

## Requirements

### Requirement: A busy save is accepted durably instead of refused

The serving HTTP process SHALL accept a save durably when the vault mutation boundary stays busy, instead of returning `MUTATION_BUSY`. Acceptance SHALL persist the save to a machine-local store that survives a process kill and a power loss before the receipt is returned. An eligible save SHALL wait for the boundary for at most the intake wait (2 s by default) before it is accepted.

#### Scenario: A save during a long hold comes back queued

- **WHEN** a long writer holds the boundary
- **AND** the owner sends an `observe_memory` save through MCP
- **THEN** within about the intake wait the call returns `success: true`, `state: "queued"`, `committed: false`, and a `queued_write.ref` of the form `exomem://queued-write/<id>`
- **AND** `user_summary` starts with "Queued, not saved yet"
- **AND** the reply names no page title or id

#### Scenario: A save during start-up comes back queued

- **WHEN** the serving process has just started, or taken over after an upgrade, and still waits for retrieval to be ready
- **AND** the owner sends an eligible save that meets a busy boundary
- **THEN** the save is queued as during a long hold, because the drainer starts before the start-up waits

### Requirement: Only eligible saves are accepted

A save SHALL be accepted only when the intake is enabled, a drainer runs in the same process, the command registry marks the command and the operation it selects as queueable, the refusal is `MUTATION_BUSY`, `MUTATION_WARMING` or `COLLECTION_STORE_BUSY` with `committed: false`, the principal is the vault owner without a delegated authorization session, the call is keyed, and its arguments fit within 4 MiB. Any save that is not accepted SHALL keep the existing `MUTATION_BUSY` contract.

#### Scenario: An ineligible write keeps the busy refusal

- **WHEN** a `maintain_memory` write meets the same busy boundary
- **THEN** it returns `MUTATION_BUSY` with `committed: false` as before

#### Scenario: A protocol step keeps the busy refusal

- **WHEN** the owner sends an `episode_memory` `prepare` step, or a `capture_source` call that carries a capture reservation, while the boundary is busy
- **THEN** it returns `MUTATION_BUSY` with `committed: false` as before
- **AND** an `episode_memory` `record` sent in the same conditions is queued

#### Scenario: A delegated caller keeps the busy refusal

- **WHEN** a caller with a delegated authorization session sends an eligible save while the boundary is busy
- **THEN** it returns `MUTATION_BUSY` with `committed: false` as before

#### Scenario: A save without an idempotency identity keeps the busy refusal

- **WHEN** a REST save without an `Idempotency-Key` header meets a busy boundary
- **THEN** it returns `MUTATION_BUSY` and queues nothing

#### Scenario: A process without a drainer keeps the busy refusal

- **WHEN** a stdio server or the CLI meets a busy boundary on an eligible save
- **THEN** it returns `MUTATION_BUSY` and queues nothing

### Requirement: A save the server cannot run again is not accepted

A save whose run the server cannot safely repeat SHALL NOT be accepted, and SHALL keep the existing `MUTATION_BUSY` contract. The writer lease's rerun-safety rule decides this at admission, as it does for absorbing a busy boundary, so such a save keeps the full capture wait.

#### Scenario: A capture of a caller's file links keeps the busy refusal

- **WHEN** a `capture_source` call that fetched a caller's temporary file links meets a busy boundary
- **THEN** it returns `MUTATION_BUSY` with `committed: false` and queues nothing, because a replay would fetch the links again or find them expired

### Requirement: The intake stays off the uncontended path

An uncontended save SHALL skip intake storage except for a known retry or the first eligible save on a legacy store without retry indexes. That first save SHALL check retained failures before execution or return a retryable refusal with the earlier effect unknown.

An idle drainer SHALL read intake storage at most once every few minutes, without writing or changing vault identities.

#### Scenario: An unreadable intake store does not block an ordinary save

- **WHEN** intake was unreadable at startup and the service knows of no matching receipt or legacy store
- **AND** an otherwise eligible save does not meet contention
- **THEN** the save commits as it would without the intake

#### Scenario: An idle legacy store defers the retry index build

- **WHEN** a service starts on a legacy store with retained failures and no open saves
- **THEN** startup does not scan the failures or write to the intake
- **AND** the first eligible save prepares the indexes and checks the retained failures before it can execute

### Requirement: Queued saves land once, in arrival order

One drainer in the serving process SHALL apply queued saves in acceptance order, through the ordinary dispatcher, as the principal that sent each save. A contention refusal during application SHALL leave the save queued and retried, without a limit on attempts. A new eligible save that arrives while saves are queued SHALL be queued behind them at once, without waiting for the queue to empty.

#### Scenario: Two clients' saves land after the hold ends

- **WHEN** saves from two clients come back queued during a long hold
- **AND** the hold ends
- **THEN** every queued save commits exactly once, in the order it was accepted

#### Scenario: An edit sent after a queued create runs after it

- **WHEN** a `remember` save is queued
- **AND** an `edit_memory` of that page arrives while the create is still queued
- **THEN** the edit is applied after the create

#### Scenario: A save behind queued saves gets its receipt at once

- **WHEN** saves are queued and not yet applied
- **AND** the owner sends another eligible save
- **THEN** the call returns its queued receipt without waiting the intake wait
- **AND** the save is applied after the earlier ones

### Requirement: A replay commits at most once

The drainer SHALL replay each save under its own durable replay identity, so a commit made before a process stop is not written again. Before a replay writes its first canonical byte, the service SHALL record durably that the replay reached its commit; when that record cannot be written, the replay SHALL be refused with nothing committed and retried. A replay that stopped before it reached its commit SHALL be replayed under a fresh identity, so a dead attempt never leaves a save stuck.

#### Scenario: A restart mid-queue loses nothing and duplicates nothing

- **WHEN** the service stops while saves are queued and one is waiting for the boundary to apply
- **AND** the service starts again
- **THEN** every queued save commits exactly once

#### Scenario: A commit record that cannot be written commits nothing

- **WHEN** a replay reaches its commit and its commit record cannot be written
- **THEN** nothing is committed by that attempt
- **AND** the save is applied exactly once later

### Requirement: A stop never waits out a replay

Stopping the drainer SHALL end a replay's waits for a busy boundary, a warm-up or its own preparation. A refusal that proves nothing committed after the stop SHALL leave the save queued. While a replay still runs at the end of the stop, the service SHALL keep its writer lease.

#### Scenario: A stop ends a waiting replay promptly

- **WHEN** the service stops while a replay waits for a busy boundary, a warm-up or its own preparation
- **THEN** the replay stops at its next check, within one boundary attempt, and the save stays queued
- **AND** the next process applies the save exactly once

### Requirement: An uncertain or unauthorised replay does not block the queue

A replay that reached its commit and whose commit cannot be proven or ruled out SHALL end `failed` with `MUTATION_OUTCOME_UNKNOWN`, keep its arguments, and SHALL NOT block the saves behind it. Before each replay of a save sent by a signed-in login, the drainer SHALL recheck that login: a login that has ended SHALL end the save `failed` with `INTAKE_LOGIN_REVOKED` and its arguments, and a session store that cannot be read SHALL leave the save queued.

#### Scenario: A stop inside an uncertain commit is visible, not stuck

- **WHEN** the service stops after a replay held the boundary and before its commit could be proven
- **AND** the service starts again without commit evidence for it
- **THEN** that save is recorded `failed` with `MUTATION_OUTCOME_UNKNOWN` and its arguments
- **AND** the saves behind it are applied

#### Scenario: A save whose login has ended is not applied

- **WHEN** a save is queued
- **AND** the login that sent it ends before the save is applied
- **THEN** the save is recorded `failed` with `INTAKE_LOGIN_REVOKED` and its arguments

### Requirement: A resend of a queued save runs nothing

While a save is queued or being applied, a resend with the same identity and payload SHALL return its receipt without running. For a retained failure within the original retry window, this also applies when the store or loaded index can identify it. The same identity with a different payload SHALL be a different save.

#### Scenario: A resend while queued runs nothing

- **WHEN** a save is queued
- **AND** the caller resends the same call with the same idempotency identity
- **THEN** the reply is the same queued receipt
- **AND** only one commit results

#### Scenario: A reused identity with a different payload is a different save

- **WHEN** a save is queued
- **AND** the caller sends a different payload with the same idempotency key
- **THEN** both saves are applied as separate commits

#### Scenario: A resend after an unresolved effect keeps the same failure receipt

- **WHEN** a queued save fails with `MUTATION_OUTCOME_UNKNOWN`
- **AND** the service restarts before the caller resends the same call with the same identity within its retry window
- **THEN** the reply names the original failed receipt and reports that its commit effect is unknown
- **AND** the service does not execute a new write

#### Scenario: An older release created two receipts

- **WHEN** more than one retained terminal receipt matches the same resend
- **THEN** the service returns the latest matching receipt still within the retry window
- **AND** when the owner dismisses that receipt, a resend can find the surviving receipt before and after restart

### Requirement: A failed queued save stays visible

A queued save whose application ends in a refusal other than contention SHALL be recorded as `failed` with the public refusal and SHALL keep its arguments. The service SHALL NOT change a queued save to make it apply, and SHALL NOT delete a failed save by itself. The owner SHALL be able to list queued and failed saves and dismiss a failed one with `exomem intake list` and `exomem intake dismiss <id>`. An applied save SHALL keep its compact outcome and drop its arguments.

#### Scenario: A stale edit fails visibly

- **WHEN** a queued `edit_memory` carries a hash guard
- **AND** the page changes before the edit is applied
- **THEN** the save is recorded `failed` with the guard's refusal
- **AND** reading it returns the refusal and the original arguments

### Requirement: The next save names failed queued saves

When queued saves have failed and no reply has named them, the next successful reply to an owner's eligible save SHALL keep its own outcome first. It SHALL give the failure count, including the `queued_writes_failed` field, and the surface's receipt lookup. It SHALL direct the caller to check the recorded outcomes before resending. Each failure SHALL be named once across restarts. Replays, reads, and other callers' replies SHALL neither carry nor take a notice.

#### Scenario: A failure is named on the next save, once

- **WHEN** a queued edit fails because its page changed
- **AND** the owner then saves a note
- **THEN** the reply starts with the save's own outcome and says that one earlier queued save failed
- **AND** the owner's following save carries no notice
- **AND** a save queued behind the failed edit, a read, or a restart does not take or repeat the notice

### Requirement: Callers can read a queued save's outcome

`review_memory(mode="queued-write")` SHALL list open and failed saves, oldest first and bounded by `limit`. With `ref` it SHALL return that save's state (`queued`, `applying`, `applied` or `failed`), its attempts, its compact outcome when applied, its refusal when failed, and its arguments while queued or failed. `coordination_status` SHALL report the queued, applying and failed counts and the age of the oldest queued save, and SHALL report `unknown` when the store cannot be read.

#### Scenario: A later session checks a queued save

- **WHEN** a save was queued in one session
- **AND** a later session reads its `ref` after the save landed
- **THEN** the read reports `applied` with the compact outcome of the commit

#### Scenario: An unreadable store is not reported as empty

- **WHEN** the intake store cannot be read
- **THEN** `coordination_status` reports the intake as `unknown`, not as zero saves

### Requirement: Only callers whose saves may queue read queued saves

Only a caller whose saves may be queued SHALL read queued saves or the intake counts; any other caller, including a delegated session of the owner, SHALL receive `QUEUED_WRITE_OWNER_ONLY` from `review_memory(mode="queued-write")`, and `coordination_status` SHALL omit the intake for it.

#### Scenario: A delegated session cannot read queued saves

- **WHEN** a caller with a delegated authorization session of the owner reads `review_memory(mode="queued-write")`
- **THEN** it receives `QUEUED_WRITE_OWNER_ONLY`

### Requirement: A save its arguments condemn is refused, not queued

Before the intake accepts a save, the server SHALL apply its argument-only checks: compact observation metadata, an episode recap's own validation, and the argument rules of `record_memory` and `plan_memory`. A save that one of them refuses SHALL get that refusal at once and SHALL NOT be queued, also when the terminal egress filter faults. A refusal that reads vault state SHALL stay at the replay, except the refusals that the requirements below define.

#### Scenario: An oversized recap behind the queue is refused at once

- **WHEN** an owner sends an `episode_memory` record whose decided item exceeds its size cap
- **AND** earlier saves are still queued
- **THEN** the call returns `EPISODE_TOO_LARGE`
- **AND** the intake holds only the earlier saves

#### Scenario: An edit of a page that a queued save creates still queues

- **WHEN** an owner sends an edit of a page that a queued save will create
- **AND** that queued save has not been applied yet
- **THEN** the edit is queued behind it, not refused for the missing page

#### Scenario: An argument refusal comes back when the egress filter faults

- **WHEN** an owner sends a `record_memory` call whose arguments its action refuses
- **AND** earlier saves are still queued
- **AND** the terminal egress filter faults
- **THEN** the call returns that refusal
- **AND** the intake holds only the earlier saves

### Requirement: A Records value its declared fields refuse is refused before queueing

Before queueing a `record_memory` append or update, the service SHALL check values against declared types, formats, enums and nested rules. It SHALL refuse only if the route is open and the writer would refuse that value first. In a store collection, an unrelated open save SHALL NOT hide a refusal the declaration decides. Any open or newly accepted save SHALL queue an edit whose refusal depends on its row. Undeclared names and required fields SHALL be checked only where the snapshot checks run.

#### Scenario: An undeclared Records value behind the queue is refused at once

- **WHEN** an owner sends a `record_memory` append whose value lies outside a field's declared enum
- **AND** the normal route is open and the writer would refuse that value first
- **AND** earlier saves are still queued
- **AND** there is no open queued save of a command that declares `sets_any_frontmatter_field`, and no open `record_memory` or `plan_memory` save carrying `manifest_text`
- **THEN** the call returns `SCHEMA_ENUM`
- **AND** the intake holds only the earlier saves

#### Scenario: A stale Records edit keeps its guard refusal

- **WHEN** an owner sends a busy `record_memory` update with an undeclared value and a stale row or container guard
- **THEN** the update is queued
- **AND** the replay returns the same stale guard refusal as a direct update

#### Scenario: An unrelated open save does not hide an undeclared value

- **WHEN** an owner sends a busy `record_memory` update with current guards and a value that the declaration refuses for any row
- **AND** an open save adds another row to that collection
- **THEN** the update gets that refusal at once
- **AND** the intake holds only the earlier save

#### Scenario: An earlier save can change the guards of a Records edit

- **WHEN** an owner sends a busy `record_memory` update that the writer would refuse first for its row or container guard
- **AND** another save is open at the queue mark or enters the intake during the value check
- **THEN** the update queues and the writer checks its guards after the earlier save

### Requirement: A Planning value that the vault does not define is refused before queueing

For store-owned Planning saves, the intake SHALL check supplied values, including an add's explicit null, against Planning and field rules. For file-backed adds, the intake SHALL check the Planning values and the missing-parent rule. It SHALL give a refusal only if the normal route is open, this is the writer's first refusal, and the required reads succeed within the intake budget. Otherwise it SHALL queue.

#### Scenario: A Planning status outside the Planning values behind the queue is refused at once

- **WHEN** an owner sends a `plan_memory` add whose `status` is null or not one of the vault's Planning statuses
- **AND** the collection is store-owned and its save route is open
- **AND** earlier saves are still queued
- **AND** there is no open queued save of a command that declares `sets_any_frontmatter_field`, and no open `record_memory` or `plan_memory` save carrying `manifest_text`
- **THEN** the call returns `INVALID_PLAN` with the statuses that the vault defines
- **AND** the intake holds only the earlier saves

#### Scenario: The busy check honours a disabled summary route

- **WHEN** an owner sends a `plan_memory` add with an undeclared enum value to a store-owned summary collection
- **AND** the summary release gate is off and the store is busy
- **THEN** the save queues for the route's own refusal at replay without disclosing the collection's enum values

#### Scenario: A read-only Cloud cell refuses a save with a backlog

- **WHEN** a Cloud cell is in read-only mode, the store is busy and an earlier save is queued
- **AND** an owner sends a Planning save with an undeclared value
- **THEN** the ordinary dispatcher refuses the write with `VAULT_READ_ONLY`
- **AND** the intake holds only the earlier save and discloses no allowed values
- **AND** the earlier save still lands, because the cell admitted it before the mode began

#### Scenario: A busy file-backed add with an invalid Planning value is refused at once

- **WHEN** an owner sends a `plan_memory` add with a priority or horizon absent from the vault's Planning values
- **AND** the file-backed collection's save route is open and the writer would refuse those values first
- **AND** earlier saves are queued and cannot change the declaration
- **THEN** the call returns the same Planning refusal as a direct add without adding a queued save

#### Scenario: A busy file-backed add missing a required parent is refused at once

- **WHEN** an owner adds an active committed item without a parent or area to a file-backed collection
- **AND** its kind requires a parent and the bounded check confirms the same first refusal as a direct add
- **AND** earlier saves are queued and cannot change the declaration
- **THEN** the call returns the same relationship refusal as a direct add without adding a queued save

#### Scenario: A busy add to a file collection is queued

- **WHEN** an owner sends a `plan_memory` add with an undeclared value for a collection-specific enum to a file-backed collection
- **AND** earlier saves are still queued
- **THEN** the save is queued
- **AND** its replay gives the same refusal as a direct add

### Requirement: The declared value check queues the save when it cannot be certain

The intake SHALL mark the queue before it reads the declaration and, after a refusal, look again from that mark. The check SHALL leave the save queued when a save open at the mark or accepted after it, in whatever state it is now, may change a declaration by its record or has no record; when a read fails or its answer is unknown; or when the egress filter faults. A declaration change outside the queue that has not committed at the check is not seen.

#### Scenario: A Records value behind a queued edit of its manifest still queues

- **WHEN** an owner sends a `record_memory` update whose value lies outside a field's declared enum
- **AND** an open queued save of a command that declares `sets_any_frontmatter_field`, or an open `record_memory` or `plan_memory` save carrying `manifest_text`, has not been applied yet
- **THEN** the update is queued behind it
- **AND** its replay checks the value against the declared fields that the queued save leaves

#### Scenario: A value that a queued revision declares is saved

- **WHEN** a `record_memory` or `plan_memory` revise that adds a value to a field's enum is queued
- **AND** an owner then sends an append or add with that value, or an update of an existing row, named by its id, with that value
- **THEN** the save is queued
- **AND** once its replay is applied, the row holds the value

#### Scenario: A value that a revision commits during the declaration read is saved

- **WHEN** a `plan_memory` revise that adds a value to a field's enum is open when the intake marks the queue for an add with that value, or enters the queue while the intake reads the declaration
- **AND** the revise commits before the intake looks at the queue again
- **THEN** the add is queued
- **AND** once its replay is applied, the row holds the value

#### Scenario: An ordinary save that commits during the declaration read leaves the refusal

- **WHEN** an owner sends an append or add whose value lies outside a field's declared enum
- **AND** an ordinary queued save is open when the intake marks the queue and is applied while the intake reads the declaration
- **THEN** the call returns `SCHEMA_ENUM`
- **AND** the intake holds no copy of the refused save

### Requirement: The intake records which queued saves may change a declaration

The intake SHALL mark an accepted save as a possible declaration change when its command declares `sets_any_frontmatter_field` or may carry non-null `manifest_text`. An unmarked legacy save SHALL also count. At the next acceptance, an older store SHALL initialise the last possible change to its highest existing sequence in fixed work without scanning its saves.

#### Scenario: A store from before the record keeps a save behind its open revision queued

- **WHEN** an intake store without that record holds an open revise that adds a value to a field's enum
- **AND** an owner sends an append or add with that value, after another busy save or while another acceptance upgrades the store
- **THEN** the save is queued
- **AND** once its replay is applied, the row holds the value

#### Scenario: A revision that an earlier release queues keeps a save with its value queued

- **WHEN** an earlier release, after a rollback, queues a revise that adds a value to a field's enum, without a record
- **AND** an owner then sends an append or add with that value
- **THEN** the save is queued
- **AND** once its replay is applied, the row holds the value

#### Scenario: The upgrade reads no stored save

- **WHEN** an intake store without that record holds open saves of several MiB each
- **AND** an owner sends a busy save
- **THEN** the save is queued
- **AND** the upgrade holds none of the stored saves in memory

#### Scenario: The first acceptance does fixed work whatever the old history holds

- **WHEN** a save reaches the intake for the first time after upgrading an older store
- **THEN** the upgrade records the last legacy sequence without scanning or sorting past saves
- **AND** the work to add the marker does not grow with the number of past saves

### Requirement: The declared value check stays within its budget whatever the queue holds

Each queue read SHALL use fixed work. The check SHALL have 0.5 s to decide. Queue lock waits, store admission and full coordinator replies SHALL use only the time left. A locked store reader SHALL stop the check. Store proofs SHALL cap SQL work. File checks SHALL consult the deadline during directory walks and log parsing. If either budget runs out, the save SHALL queue. The service SHALL release any borrowed checkout before returning the receipt, even after the decision deadline.

#### Scenario: A Planning save queues when its authorisation proof needs too much SQL

- **WHEN** an owner sends a busy Planning save with an undeclared value
- **AND** the store needs more SQL work than the busy check allows to authorise the save
- **THEN** the save is queued
- **AND** its replay follows the normal store checks

#### Scenario: A busy save reads no more of a longer queue

- **WHEN** an owner sends an append or add whose values the vault declares, or one whose value lies outside a field's declared enum
- **AND** earlier saves are still queued
- **THEN** the first save is queued and the second is refused with `SCHEMA_ENUM`
- **AND** the reads of the queue for each cost the same as behind a shorter queue

#### Scenario: A queue that answers after the budget queues the save

- **WHEN** an owner sends an append or add whose value lies outside a field's declared enum
- **AND** earlier saves are still queued
- **AND** the queue answers the look after the refusal only once the budget has run out
- **THEN** the save is queued
- **AND** its replay refuses it with `SCHEMA_ENUM`

#### Scenario: An open that spends most of the budget on a locked queue queues the save within it

- **WHEN** an owner sends an append or add whose value lies outside a field's declared enum
- **AND** another connection locks the queue, and opening the queue spends most of the budget
- **THEN** the save is queued within about the budget
- **AND** its replay refuses it with `SCHEMA_ENUM`

### Requirement: A Planning update is refused before queueing only for an item its store reads by key

A `plan_memory` update or triage with a value that the Planning check refuses SHALL be refused before queueing only when it names its item by `plan_id` and both guards, the store that owns the collection reads that item by its key, the guards equal the collection's container hash and the item's version, the caller reads the item whole, and, for a field the Planning values govern, the item does not store that value. Otherwise the save SHALL be queued.

#### Scenario: A busy Planning update that keeps a removed status is queued

- **WHEN** an item of a store-owned Planning collection stores a status that the owner has since removed from the Planning values
- **AND** an owner sends a `plan_memory` update of that item with the same status while the store is busy
- **THEN** the update is queued

#### Scenario: Another item's removed status on a busy store is refused at once

- **WHEN** an item of a store-owned Planning collection stores a status that the owner has since removed from the Planning values
- **AND** an owner sends a `plan_memory` update of another item, by its `plan_id` and both guards, with that status while the store is busy
- **THEN** the call returns `INVALID_PLAN` with the statuses that the vault defines
- **AND** the intake holds no copy of the update

#### Scenario: A busy update by a stale item id is queued

- **WHEN** an owner queries a Planning item and then changes it
- **AND** the owner sends a `plan_memory` update with the item's old `item_id` and a status outside the Planning values while the store is busy
- **THEN** the update is queued, not refused for its status

#### Scenario: A busy update of a file collection is queued

- **WHEN** an owner sends a `plan_memory` update or triage of a file collection item with a status outside the Planning values
- **AND** earlier saves are still queued
- **THEN** the save is queued
- **AND** its replay refuses it with `INVALID_PLAN`

### Requirement: The Planning check leaves the rest to the replay

The Planning check SHALL leave to the replay a governed value when the caller cannot read the vault's Planning values, an update's or a triage's null, and a save that its commit refuses first for another reason, such as an area's triage. Planning's own single-field rules MAY stay there: the title's length, the fixed lifecycle set, window dates, the bound on results and motivation references. Rules that join fields SHALL stay there, such as the lifecycle rules and what an area may carry.

#### Scenario: A busy area add with fields an area may not carry is refused at the replay for what an area carries

- **WHEN** an owner sends a `plan_memory` add of an area whose `status` is not one of the vault's Planning statuses and whose custom field's value lies outside its declared enum
- **AND** the collection is store-owned
- **AND** earlier saves are still queued
- **THEN** the add is queued
- **AND** its replay refuses it with `INVALID_PLAN` because an area cannot carry a status

#### Scenario: A busy triage of an area is refused at the replay as a direct triage is

- **WHEN** an item of a store-owned Planning collection is an area
- **AND** an owner sends a `plan_memory` triage of it, by its `plan_id` and both guards, that sets `parent` to null and `kind` to a value that Planning does not define, while the store is busy
- **THEN** the triage is queued
- **AND** its replay refuses it with `INVALID_PLAN` because only an active deliverable plan can be triaged

#### Scenario: A busy triage with a malformed transition is refused at the replay as a direct triage is

- **WHEN** an owner sends a `plan_memory` triage of an active work item of a store-owned Planning collection, by its `plan_id` and both guards, whose `transition` sets `kind` to a value that Planning does not define and also sets `status` to null, while the store is busy
- **THEN** the triage is queued
- **AND** its replay refuses it with `INVALID_PLAN_ARGUMENTS` because the transition is invalid

### Requirement: The Planning check judges an area save by the fields it gives

A `plan_memory` save of an item that is or was an area, which gives it a field that an area may not carry, SHALL be left whole to the replay, whose area rule judges it. An add's null gives its field. An update's or a triage's null deletes its field and gives none, so the check SHALL still judge that save's other values.

#### Scenario: A busy area update that deletes a field it lacks is refused for its other value

- **WHEN** an item of a store-owned Planning collection is an area with no parent
- **AND** an owner sends a `plan_memory` update of it, by its `plan_id` and both guards, that sets `parent` to null and a custom field to a value outside its declared enum, while the store is busy
- **THEN** the call returns `SCHEMA_ENUM`
- **AND** the intake holds no copy of the update

### Requirement: The declared value refusal holds nothing and equals the direct refusal

A declared Records refusal SHALL carry the refusal code, the field, the allowed values in its message and the per-field issues. A declared Planning refusal SHALL carry the code and message that the commit's rule gives for that value. Each SHALL carry the remediation that the direct call gives for the same input, and SHALL hold nothing: no candidate is held and the intake keeps no copy of the save. It SHALL leave through the same terminal egress filter as a direct refusal.

#### Scenario: A busy refusal leaves through the egress filter as a direct one does

- **WHEN** a collection's declared values include a credential
- **AND** an owner sends an `add_record` with an undeclared value, once directly and once behind the queue
- **THEN** both calls return `SCHEMA_ENUM` with the credential blocked
- **AND** the busy refusal says that nothing is held

#### Scenario: A busy file-backed Planning update gets the direct remediation

- **WHEN** an owner sends a `plan_memory` update of a file-backed item that names an undeclared field, once directly and once behind the queue
- **THEN** both calls return `INVALID_PLAN` with the same message and the same remediation

### Requirement: A retained refusal keeps its replay identity

As the one exception to the fresh identity that "A replay commits at most once" gives a replay that stopped before its commit: when its identity holds a retained definitive refusal, the drainer SHALL keep it and report the refusal unchanged. Its lookup SHALL be read-only, indexed and bounded. On a timeout the drainer SHALL look again; after a bounded run of lookup errors it SHALL fail that save with a code naming the lookup. Neither SHALL assign a fresh identity or drop the arguments.

#### Scenario: A retained refusal survives a stop before the queue records it

- **WHEN** a replay is refused definitively and the service stops before the queue records the refusal
- **AND** the service starts again
- **THEN** the save is replayed under the same identity and ends with that refusal
- **AND** nothing is committed

#### Scenario: A refusal lookup that keeps failing ends one save, not the queue

- **WHEN** a replay stopped before its commit and its refusal lookup keeps failing with an error
- **THEN** that save ends failed with a code that names the lookup, keeping its arguments and identity
- **AND** the saves behind it are applied

### Requirement: An untyped link to a page that exists is refused before queueing

Before a `create_note` or `edit_note` save queues, the intake SHALL refuse a plain link or generic relation it adds to a target that resolves, with its commit's code and options.
It SHALL judge from a warm corpus and link resolver within the declared check's budget.
An unresolved target, a cold index, a spent budget, or an open save that may set a page's frontmatter SHALL leave the save queued.

#### Scenario: A busy save's plain link to an existing page is refused
- **WHEN** a busy `create_note` adds `- links_to [[Hub]]` under `## Relations` and the page Hub exists
- **THEN** the call is refused with `PLAIN_LINK_REFUSED` and its options, and nothing queues

#### Scenario: A forward link still queues
- **WHEN** a busy `create_note` adds a plain link to a page that does not exist yet
- **THEN** the save queues

#### Scenario: An edit that keeps an existing plain link queues
- **WHEN** a busy `edit_note` changes a page that already holds a plain link and adds none
- **THEN** the save queues

#### Scenario: A queued supersede is not counted
- **WHEN** a supersede of the page is queued ahead and a later busy `edit_note` adds a plain link on it
- **THEN** the later save may be refused at call time, and a resend after the supersede commits judges the retired page

#### Scenario: A save queued ahead leaves the link to the replay
- **WHEN** a queued `edit_note` changes a page and a later busy `edit_note` adds a plain link on that page
- **THEN** the later save queues, and its replay judges the link against the page the earlier save left

### Requirement: A save whose target or source does not exist is refused before queueing

Before a save queues, the intake SHALL refuse an `observe_memory` or `replace_memory` save whose page, a `record_memory` or `plan_memory` save whose collection title, or a `remember` or `edit_memory` save whose cited source does not exist, with its commit's code. The refusal SHALL stand only while no save that is open, accepted since the check began or in flight may supply what is missing. A spent budget, a cold index or an unreadable queue SHALL queue the save. Neither SHALL apply to `by`.

#### Scenario: A mistyped page behind an unrelated queued note is refused

- **WHEN** a queued `remember` will create a page whose title and file name differ from the name that a busy `observe_memory` sends
- **AND** no page has that name
- **THEN** the observation gets `NOT_FOUND` with the closest titles, or the step that finds or creates the page
- **AND** the intake holds only the earlier save

#### Scenario: An observation names a queued note by the file name it will get

- **WHEN** a queued `remember` will create a page
- **AND** a busy `observe_memory` names that page by its title or by the file name that its title or slug gives it
- **THEN** the observation queues and lands on the page after the note

#### Scenario: A queued save may add the cited source

- **WHEN** a busy `remember` cites a source that does not exist
- **AND** a save that may add a page is open
- **THEN** the note queues and its replay judges the citation

#### Scenario: A mistyped collection title behind a queued note is refused

- **WHEN** a busy `record_memory` append names a collection title that no collection has
- **AND** no open save may give a collection that title
- **THEN** the append gets the commit's refusal at once

#### Scenario: A replacement names a note whose own save still waits

- **WHEN** a queued `remember` will create a page, and a busy `replace_memory` names that page in `by`
- **THEN** the replacement gets `NOT_FOUND` at once, because its replay would link no note that `by` did not name on arrival
- **AND** the intake holds only the earlier save

### Requirement: An observation that its page's type or the registry refuses is refused before queueing

Before an `observe_memory` save queues, the intake SHALL refuse a kind or relation that the registry does not admit for the page, and a change of a profile page sent without its preview, with the commit's code. The refusal SHALL stand only while no save that is open, accepted since the check began or in flight may set a frontmatter field or make the sent title or file name mean another page. A refusal that read a target unit SHALL stay at the replay.

#### Scenario: An unknown kind behind an unrelated save is refused

- **WHEN** a busy `observe_memory` states a kind that the registry does not hold
- **AND** the open saves are observations
- **THEN** the call gets `UNSUPPORTED_SEMANTIC_KIND` and nothing queues for it

#### Scenario: A queued replacement may move the title

- **WHEN** a busy `observe_memory` names a page by its title
- **AND** a `replace_memory` save is open
- **THEN** the observation queues and its replay judges the page that the title then names

#### Scenario: A queued edit may change the page's type

- **WHEN** a queued `edit_memory` sets the type of a profile page to an ordinary type
- **AND** a busy `observe_memory` adds a line to that page without a preview
- **THEN** the observation queues and lands after the edit

### Requirement: A busy save's undeclared or missing required field is refused before queueing

Where the snapshot checks run, the intake SHALL refuse at the call a Records append or update, and a file-backed Planning update, whose own values name an undeclared field or leave out a required one, with the direct call's code and message. It SHALL queue the save while an open save may change the declaration. A Records refusal of an undeclared field SHALL carry `retry_with` with `new_fields` and no held candidate, and SHALL stand without it when reading that step runs out of its allowance.

#### Scenario: A busy file-backed Records append with an undeclared field is refused at once

- **WHEN** an owner sends a `record_memory` append to a file-backed collection with a field that the collection does not declare
- **AND** earlier saves are still queued and cannot change the declaration
- **THEN** the call returns `SCHEMA_UNKNOWN_FIELD` with the direct call's message
- **AND** the refusal carries `retry_with` naming the field under `new_fields`
- **AND** the intake holds only the earlier saves

#### Scenario: The next step runs out of its allowance

- **WHEN** the same append is sent and reading the next step exhausts its own allowance
- **THEN** the call still returns `SCHEMA_UNKNOWN_FIELD`
- **AND** the refusal carries no `retry_with`

#### Scenario: A busy file-backed Planning update with an undeclared field is refused at once

- **WHEN** an owner sends a `plan_memory` update of an existing item of a file-backed collection by its `plan_id`
- **AND** the changes name a field that the plan does not declare, or delete a required field
- **AND** earlier saves are still queued and cannot change the declaration
- **THEN** the call returns `INVALID_PLAN` with the direct update's message
- **AND** the intake holds only the earlier saves

#### Scenario: A queued revision that declares the field still queues the update

- **WHEN** a `plan_memory` revision that declares the field is queued
- **AND** an owner sends an update of a file-backed Planning item that sets that field
- **THEN** the update is queued behind the revision

#### Scenario: A Cloud cell leaves the check to the writer

- **WHEN** a Cloud cell whose snapshot checks are off receives such an update while the store is busy
- **THEN** the update is queued and the replay gives the refusal

### Requirement: A busy save to a folder path is refused before queueing

The intake SHALL refuse at the call a Records or Planning save whose `collection` is a path with no manifest name, with the code, message and remediation that the direct call gives, unless an open save may change a declaration. It SHALL queue the save while such a save is open, in flight or accepted since the check began.

#### Scenario: A folder path is refused at once

- **WHEN** an owner sends a `record_memory` append or a `plan_memory` add to the path of a folder, whether the folder holds a collection or not, while an earlier save is queued
- **THEN** the call returns `INVALID_COLLECTION_PATH` with the direct call's message and remediation
- **AND** the intake holds only the earlier save

#### Scenario: A queued creation keeps the save queued

- **WHEN** a `plan_memory` creation of a collection is queued
- **AND** an owner sends an add to the folder path of that collection
- **THEN** the add is queued behind the creation

### Requirement: The queue listing says when the service is starting

`evermatter intake` SHALL answer `SERVICE_STARTING`, with the instruction to run the command again, when the service holds the store's initialization lock past its wait, and SHALL never end in a traceback.

#### Scenario: The listing during a restart

- **WHEN** the service holds the idempotency store's initialization lock
- **AND** an owner runs `evermatter intake list`
- **THEN** the command exits with status 1 within the lock's wait and prints `SERVICE_STARTING` with a remediation

### Requirement: A busy file-backed add or edit by row id of an undeclared field is refused before queueing

Where the snapshot checks run, the intake SHALL refuse at the call two file-backed saves of an undeclared field, with the direct call's code and message: a Planning add that names no parent and no area, and a Records edit by row id whose row the snapshot holds at the version that the id names. A Records refusal SHALL carry `retry_with` with `new_fields`. It SHALL queue the save while an open save may change a declaration, and SHALL leave every other refusal of an edit by row id to the replay.

#### Scenario: A busy file-backed Planning add with an undeclared field is refused at once

- **WHEN** an owner sends a `plan_memory` add to a file-backed collection with a field that the plan does not declare
- **AND** earlier saves are still queued and cannot change a declaration
- **THEN** the call returns `SCHEMA_UNKNOWN_FIELD` with the direct call's message
- **AND** the intake holds only the earlier saves

#### Scenario: A busy file-backed Records edit by row id with an undeclared field is refused at once

- **WHEN** an owner sends a `record_memory` update by `item_id` of a row of a file-backed collection with a field that the collection does not declare
- **AND** earlier saves are still queued and cannot change a declaration
- **THEN** the call returns `SCHEMA_UNKNOWN_FIELD` with the direct call's message
- **AND** the refusal carries `retry_with` naming the field under `new_fields`
- **AND** the intake holds only the earlier saves

#### Scenario: A queued revision that declares the field still queues the save

- **WHEN** a revision of the collection's manifest that declares the field is queued
- **AND** an owner sends the add or the edit by row id that sets that field
- **THEN** the save is queued behind the revision and applied

#### Scenario: A Cloud cell leaves the check to the writer

- **WHEN** a Cloud cell whose snapshot checks are off receives such a save while the store is busy
- **THEN** the save is queued and the replay gives the refusal

### Requirement: A busy save to a manifest path that no file holds is refused before queueing

The intake SHALL refuse at the call a Records or Planning save whose `collection` is a manifest path that names no file, with the code and message that the direct call gives, `COLLECTION_NOT_FOUND`, unless an open save may change a declaration. It SHALL queue the save while such a save is open, in flight or accepted since the check began, but SHALL answer busy while a create of this path that lists the files before its turn, and that the queue does not apply, is in flight.

#### Scenario: A manifest path that no file holds is refused at once

- **WHEN** an owner sends a `record_memory` append or a `plan_memory` add to a manifest path that no file holds, while an earlier save is queued
- **THEN** the call returns `COLLECTION_NOT_FOUND` with the direct call's message
- **AND** the intake holds only the earlier save

#### Scenario: A queued creation keeps the save queued

- **WHEN** a `record_memory` creation of a collection at that manifest path is queued
- **AND** an owner sends an append to the path
- **THEN** the append is queued behind the creation and applied

#### Scenario: A creation that is not queued makes the save busy

- **WHEN** a creation at that manifest path that lists the vault's files before its turn runs without having been queued
- **AND** an owner sends an append to the path
- **THEN** the append answers busy and does not queue

### Requirement: A kept save keeps its accessible held uploads

In addition to the staged files in “A kept save keeps its staged files”, a kept save SHALL pin each unstaged held file that its call sends and its request can open. It SHALL use the hold's current binding, link the payload under the hold's claim lock, and verify its size and SHA-256 before publishing the pin with the row. The original hold SHALL remain available under its original binding and deadline. Cancelling that hold SHALL leave the row's pin available.

#### Scenario: Another session redeems the kept file

- **WHEN** a save is refused before staging a held file and the row pins it
- **THEN** a later session with access to the kept row can redeem its exact bytes after the original hold expires
- **AND** the row releases its pin through the existing landing, dismissal and erasure rules

#### Scenario: A held file cannot be kept

- **WHEN** a hold cannot be opened, is already claimed, or the file would exceed the kept byte allowance
- **THEN** a row whose remaining input fits keeps the rest of the input and identifies the file to attach again in the initial refusal and in the receipt
- **AND** the response reveals no information about a hold the caller cannot open and offers no redeem without the missing file
- **AND** the existing cap rules still apply if the row itself cannot be kept

#### Scenario: The exact save is sent again

- **WHEN** the original session sends the same call using its held files while a redeem of the kept row may run
- **THEN** the two calls use the row's existing claim and only one can save the files
- **AND** a complete save closes the row and releases its pins

#### Scenario: The process stops before the row commits

- **WHEN** the service stops after placing a pin and before committing its row
- **THEN** the existing pending-pin sweep removes the unpublished pin and leaves the original hold in its session

### Requirement: A save that its page's front matter condemns is refused before queueing

Before it queues, the intake SHALL refuse with the commit's code an `observe_memory` save to a page without front matter, and a typed `edit_memory` save that leaves a page without a compiled type in a folder that needs one. Each refusal SHALL stand only while no save that is open, accepted since the check began or in flight may set a frontmatter field or make the sent title or file name mean another page. A grouped edit SHALL stay at the replay.

#### Scenario: A page without front matter behind an unrelated save

- **WHEN** a busy `observe_memory` names a page that has no front matter
- **AND** the open saves are observations
- **THEN** the call gets `FRONTMATTER_REQUIRED` and nothing queues for it

#### Scenario: A queued edit may give the page its front matter

- **WHEN** a queued `edit_memory` gives that page its front matter
- **AND** a busy `observe_memory` adds a line to it
- **THEN** the observation queues and lands after the edit

#### Scenario: A typed edit leaves a page of a type folder without a type

- **WHEN** a busy typed `edit_memory` changes the text of a page that has no front matter in a folder of compiled notes
- **THEN** the call gets the commit's `SEMANTIC_CONTRACT_BLOCKED` refusal, which names `COMPILED_TYPE_MISMATCH`
- **AND** nothing queues for it
