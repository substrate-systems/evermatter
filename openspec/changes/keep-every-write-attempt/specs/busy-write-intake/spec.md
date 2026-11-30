## ADDED Requirements

### Requirement: A refused covered save keeps its input

When the service refuses a covered save after authorization, it SHALL keep the save's full arguments as one `kept` row before it replies. Authority refusals SHALL keep nothing: an invalid credential, the owner check, a session grant, egress and a Cloud read-only cell. Stored arguments SHALL NOT carry an authorization session credential. Only a caller whose principal the intake may record SHALL get a kept row. A refusal inside an intake replay SHALL keep only that replay's failed row.

#### Scenario: A refused typed call is kept after authorization only

- **WHEN** the owner calls `create_note` with a field that the tool does not take
- **THEN** the intake holds a `kept` row with the full arguments
- **AND** the same call sent with an invalid credential is refused with nothing kept

#### Scenario: A stored row carries no session credential

- **WHEN** a refused covered save arrived with an authorization session credential
- **THEN** its `kept` row holds every other argument and no credential

#### Scenario: A Cloud read-only cell keeps nothing

- **WHEN** a covered save reaches a Cloud cell that is read-only
- **THEN** the call returns the read-only refusal
- **AND** the cell writes no intake row

#### Scenario: A delegated session's refusal keeps nothing

- **WHEN** a delegated authorization session sends a covered save that its schema refuses
- **THEN** the call returns the refusal with no `kept` reference
- **AND** the intake holds no row for it

#### Scenario: A failed replay keeps no second row

- **WHEN** the drainer replays a queued save and the replay is refused
- **THEN** the intake holds only that save's failed row

### Requirement: Covered operations declare custody and targets as data

Each covered operation SHALL declare custody and its target fields on its operation entry. The service SHALL derive the covered saves and their target keys from those entries, with no second list of commands or fields in code.

#### Scenario: An operation entry decides custody

- **WHEN** an operation entry declares custody
- **THEN** a refused save of that operation is kept
- **AND** a refused save of an operation without custody keeps today's refusal

### Requirement: A refused save's reply names its kept reference

The reply to a refused covered save SHALL lead with a sentence that starts "Not saved:", names the reason and gives the `kept` row's reference. It SHALL carry `kept` with that reference and the complete `redeem_save` call. It SHALL NOT say that the save was saved or queued. Codes, request ids and the row's state SHALL go in the diagnostics part.

#### Scenario: A refusal on an idle vault names the kept input

- **WHEN** the owner sends `add_record` with a value that the collection's schema refuses
- **AND** no other save is waiting
- **THEN** the reply leads with "Not saved:", the reason and a reference
- **AND** the reply carries `kept` with that reference and a complete `redeem_save` call

### Requirement: Identical refusals share one row and wait out a grace

Identical refused calls from one caller scope SHALL share one `kept` row, which counts the attempts and keeps the latest refusal. A `kept` row SHALL stay out of `unsettled_writes` for 600 s after its latest refusal, then appear there until it is redeemed, superseded or dismissed.

#### Scenario: Identical refusals share one row

- **WHEN** the owner sends the same refused call twice
- **THEN** the intake holds one `kept` row with an attempt count of 2
- **AND** both replies name the same reference

#### Scenario: A kept row is named once the grace ends

- **WHEN** 600 s pass after a kept row's latest refusal and nobody redeems, supersedes or dismisses it
- **THEN** the sending login's next replies name it in `unsettled_writes`
- **AND** a row redeemed within the 600 s is never named

### Requirement: A busy save that the intake cannot queue is kept

A busy covered save that the intake does not queue SHALL be kept as a `kept` row. This covers a save with no idempotency origin or with signed-link files, an operation that does not queue when busy, and a service with no drainer. The busy Records declared-value refusal SHALL be kept. A busy file capture that answers `committed: null` SHALL be kept with that mark and stay redeemable. A busy save that the intake queues today SHALL be queued as today.

#### Scenario: An unkeyed busy save is kept

- **WHEN** the store is busy and the owner sends a covered save with no idempotency key from the CLI
- **THEN** the reply leads with "Not saved:" and names a kept reference
- **AND** the intake holds the save's full arguments

#### Scenario: A busy declared-value refusal is kept

- **WHEN** the store is busy and the owner sends a Records value that the collection does not declare
- **THEN** the call returns that refusal with a kept reference
- **AND** the save is not queued

#### Scenario: A busy file capture is kept as possibly partial

- **WHEN** a file capture stores two files and the store is busy for the third
- **THEN** the refusal carries `committed: null` and a kept reference
- **AND** a redeem of that reference returns the two earlier files as `already_stored` and stores the third

#### Scenario: A queueable busy save is queued, not kept

- **WHEN** the store is busy and the owner sends an eligible keyed save while the drainer runs
- **THEN** the intake queues the save and returns its receipt
- **AND** the intake holds no `kept` row for it

### Requirement: A keyed save's claim carries its arguments until its outcome is known

A keyed covered save SHALL store its arguments, up to 4 MiB, and its receipt vault root on its idempotency claim when the claim is inserted. The terminal update SHALL clear both. Before an uncommitted refusal deletes a claim, the idempotency store SHALL write the `kept` row from the claim's arguments, also when the refusal comes after the caller's wait has ended. One idempotency identity SHALL NOT have both an open receipt and a `kept` row.

#### Scenario: A committed keyed save leaves no arguments

- **WHEN** a keyed covered save commits
- **THEN** its claim's terminal record holds no arguments and no receipt vault root
- **AND** the intake holds no row for it

#### Scenario: A refusal after the wait ended is kept

- **WHEN** a keyed covered save returns `MUTATION_ACKNOWLEDGEMENT_PENDING` to its caller
- **AND** the store worker later refuses it uncommitted
- **THEN** the intake holds a `kept` row with the save's full arguments
- **AND** the caller's next reply after the grace names it in `unsettled_writes`

#### Scenario: A commit after the wait ended keeps nothing

- **WHEN** a keyed covered save returns `MUTATION_ACKNOWLEDGEMENT_PENDING` and later commits
- **THEN** the intake holds no `kept` row for it

### Requirement: A refusal after an unkeyed caller stopped waiting is kept

When a covered unkeyed save returns `MUTATION_ACKNOWLEDGEMENT_PENDING` to its caller, the store worker SHALL write a later uncommitted refusal of that save as a `kept` row, from the arguments that the call captured.

#### Scenario: An unkeyed refusal after the wait ended is kept

- **WHEN** an unkeyed covered save on the CLI returns `MUTATION_ACKNOWLEDGEMENT_PENDING`
- **AND** the store worker later refuses it uncommitted
- **THEN** the intake holds a `kept` row with the save's full arguments

### Requirement: An unknown outcome is kept for the owner

`MUTATION_OUTCOME_UNKNOWN` SHALL end as a `failed` row marked outcome unknown, with its arguments. Its reply SHALL lead with "Not confirmed:" and name the title. A row marked outcome unknown SHALL NOT be redeemable.

#### Scenario: An unknown outcome waits for the owner

- **WHEN** a covered save ends with `MUTATION_OUTCOME_UNKNOWN`
- **THEN** the reply leads with "Not confirmed:" and names the title
- **AND** the intake holds a `failed` row marked outcome unknown with the full arguments
- **AND** `redeem_save` on its reference is refused and names the owner's settlement

### Requirement: A dead-owner sweep finds claims whose process died

The serving process SHALL run a sweep at start and on a 30 s timer, in bounded batches. With no serving process, the next writer process SHALL run one bounded sweep at start. The sweep SHALL consider only `executing` claims whose owner lock is provably free and that no intake row names. It SHALL write one intake row per claim and SHALL NOT rewrite the claim.

#### Scenario: A live owner's claim is left alone

- **WHEN** a claim is `executing` and its owner lock is held
- **THEN** the sweep writes nothing for it

#### Scenario: A later sweep skips a settled claim

- **WHEN** the sweep has written a row for a claim
- **THEN** the next sweep writes no second row for it
- **AND** the claim stays as it was

### Requirement: The sweep settles a claim by evidence, then target, then the owner

The sweep SHALL check the claim's commit evidence first, with the check that an invocation uses. It SHALL write `applied`, with no arguments, when the evidence verifies or the target holds exactly the intended values. A create whose target is missing, read within the sweep window, SHALL be `failed` with `committed: false`. Every other claim SHALL be `failed`, outcome unknown, with its arguments. The window SHALL be the mutation timeout plus two sweep intervals; a negative age is outside it.

#### Scenario: A commit with evidence settles as applied

- **WHEN** a keyed save's process dies after its commit receipt is written and before its terminal update
- **THEN** the sweep writes an `applied` row with no arguments

#### Scenario: A missing create inside the window is redeemable

- **WHEN** a keyed create's process dies before its commit
- **AND** the sweep reads the claim within the sweep window and finds no target
- **THEN** the intake holds a `failed` row with `committed: false` and the full arguments
- **AND** `redeem_save` on its reference runs the create

#### Scenario: A missing create outside the window waits for the owner

- **WHEN** a keyed create's process died
- **AND** the first sweep runs at start, after the sweep window has passed
- **THEN** the intake holds a `failed` row marked outcome unknown with the full arguments

#### Scenario: An append with no evidence waits for the owner

- **WHEN** a keyed append's process dies and no commit evidence verifies
- **AND** its target does not hold exactly the intended values
- **THEN** the intake holds a `failed` row marked outcome unknown with the full arguments

### Requirement: `redeem_save` runs a kept save with its corrections

The service SHALL expose one write operation, `redeem_save`, on every generated surface. It SHALL take `ref` and `overrides` under a receipt read's scope check. It SHALL merge the overrides into the stored arguments in the row's argument form, drop each field whose override is null, validate the merged call with the tool's own rules and run it as a keyed save. A success SHALL close the row as `applied` and clear its arguments. A refusal SHALL return the row to `kept` with the new refusal.

#### Scenario: A redeem with a correction commits once

- **WHEN** a kept `add_record` failed because one value has the wrong type
- **AND** the agent calls `redeem_save` with the reference and the corrected value
- **THEN** the record commits once
- **AND** the row is `applied` and holds no arguments

#### Scenario: A null override removes a field

- **WHEN** a kept save failed because of a field that the operation does not take
- **AND** the agent redeems it with that field set to null
- **THEN** the merged call carries no such field and commits

#### Scenario: A failed redeem keeps the row

- **WHEN** a redeem's merged call is refused
- **THEN** the row is `kept` again with the new refusal
- **AND** the refusal names every failing field

### Requirement: A kept row is redeemed at most once

Only one redeem of a row SHALL run at a time, under an identity derived from the reference and the overrides. The same redeem sent again SHALL return the first outcome. Another redeem of the row while one runs SHALL get a retryable busy refusal. A redeem of an `applied` row, other than its own, SHALL write nothing and report `mutated: false`. A dismissed, unknown or foreign reference SHALL get one not-found answer. A superseded row SHALL stay redeemable.

#### Scenario: The same redeem sent twice writes once

- **WHEN** the agent sends the same `redeem_save` call twice
- **THEN** the second call returns the first call's outcome
- **AND** one write exists

#### Scenario: A second redeem waits while one runs

- **WHEN** a redeem of a row is running
- **AND** a redeem of the same row with other overrides arrives
- **THEN** the second call gets a retryable busy refusal

#### Scenario: A redeem of an applied row writes nothing

- **WHEN** a row is `applied`
- **AND** a redeem other than its own arrives
- **THEN** the reply says the save is already applied, names that outcome and reports `mutated: false`

#### Scenario: A dismissed or foreign reference is not found

- **WHEN** a redeem names a dismissed row, a reference that never existed, or another account's row
- **THEN** each call gets the same not-found answer

#### Scenario: A superseded row stays redeemable

- **WHEN** a later save superseded a kept row
- **AND** the agent redeems the kept row
- **THEN** the redeem runs the kept content

### Requirement: The sweep resolves a redeem whose process died

A row in `redeeming` SHALL record the redeem key and its owner attempt. Once that owner lock is provably free, the sweep SHALL resolve the row from the redeem's own claim:

- no claim: the row returns to `kept`;
- a terminal claim: the row takes that outcome, as a live redeem would;
- an `executing` claim: the claim rule of the dead-owner sweep applies.

#### Scenario: A redeem that never reached its claim returns to kept

- **WHEN** a redeem's process dies after the row became `redeeming` and before its claim was inserted
- **THEN** the sweep returns the row to `kept`

#### Scenario: A redeem that finished before its process died is applied

- **WHEN** a redeem's claim holds a committed terminal outcome and the redeeming process died before it updated the row
- **THEN** the sweep closes the row as `applied` and clears its arguments

#### Scenario: A redeem cut short mid-call follows the claim rule

- **WHEN** a redeem's process dies while its claim is `executing`
- **THEN** the sweep settles the row by the commit evidence, then by the target, else as outcome unknown

### Requirement: An agent prepares the owner's settlement of an unknown outcome

An agent SHALL be able to prepare the settlement of a row marked outcome unknown through the review decision tool, with the decision `settle`, an outcome of `landed` or `not_landed`, and its reason. Preparing SHALL change nothing else. The reply SHALL give a sentence for the person and a confirmation link bound to the row, its version and the outcome, single-use and valid for 24 hours.

#### Scenario: An agent prepares a settlement

- **WHEN** the agent sends `decide_review_item` with `settle`, `not_landed` and a reason for a row marked outcome unknown
- **THEN** the reply gives a sentence for the person and a confirmation link
- **AND** the row is still marked outcome unknown

### Requirement: Only the person completes a settlement

No MCP tool, REST command or bearer credential SHALL complete a settlement. A personal service SHALL complete it on a page that requires a fresh interactive owner sign-in and a form post bound to that browser transaction. A Cloud cell SHALL complete it only with a gateway confirmation assertion for that row, version and outcome. A local install SHALL also offer `evermatter intake settle <ref>`. `landed` SHALL close the row as applied; `not_landed` SHALL make it `failed` with `committed: false`.

#### Scenario: An agent cannot complete a settlement

- **WHEN** a caller posts to the confirmation route with an MCP token or a REST key and no browser sign-in
- **THEN** the route refuses the call
- **AND** the row is unchanged

#### Scenario: The person confirms that the save did not land

- **WHEN** the person signs in on the confirmation page and confirms `not_landed`
- **THEN** the row is `failed` with `committed: false`
- **AND** `redeem_save` on its reference runs the save

#### Scenario: The person confirms that the save landed

- **WHEN** the person confirms `landed`
- **THEN** the row closes as applied and holds no arguments

#### Scenario: A stale link does nothing

- **WHEN** the person opens a link after it was used, after it expired, or after the row changed
- **THEN** the page refuses it and the row is unchanged

#### Scenario: A Cloud cell waits for the gateway's assertion

- **WHEN** a Cloud cell receives a completion without a gateway confirmation assertion for that row
- **THEN** the cell refuses it

#### Scenario: The local command settles a row

- **WHEN** the owner runs `evermatter intake settle <ref> --landed` on the machine that hosts the vault
- **THEN** the row closes as applied and holds no arguments

### Requirement: A later save to the same target supersedes a kept row

A successful covered save SHALL look up its target key among the scope's open `kept` rows. A match SHALL mark the row superseded: it leaves `unsettled_writes`, keeps its arguments, stays redeemable and stays in owner review as "a later save wrote the same target". A kept row named in `unsettled_writes` SHALL say that a later save may already hold it and that the agent checks before it redeems.

#### Scenario: A later row with the same natural key supersedes the kept row

- **WHEN** an `add_record` was kept
- **AND** a later `add_record` to the same collection and natural key commits
- **THEN** the kept row is superseded and leaves `unsettled_writes`
- **AND** owner review still lists it with its arguments

#### Scenario: A match missed in another process stays visible

- **WHEN** another process commits a save to the same target without finding the kept row
- **THEN** the kept row stays in `unsettled_writes`
- **AND** its entry says that a later save may already hold it and to check before redeeming

### Requirement: Target keys come from results and arguments

A Records save's target key SHALL be the result's collection id with its item key. A kept row's target key SHALL be computed from its arguments when the row is written, or be absent when it cannot be derived. A successful save SHALL write to the intake only on a match. A process with no intake store SHALL make no intake lookup.

#### Scenario: A kept row without a target key is not superseded

- **WHEN** a kept row's arguments give no target key
- **THEN** only a redeem or a dismissal closes it

#### Scenario: A save on a machine with no intake store makes no lookup

- **WHEN** a CLI save commits on a vault that has no intake store
- **THEN** the save opens no intake database

### Requirement: A kept save keeps its files

When a covered save fails after it staged a fetched or held file, the service SHALL keep the file as a pinned hold instead of deleting it or letting it expire. A pinned hold SHALL leave the session's hold quota and binding, be bound to the row's scope and count against the scope's byte cap. A redeem or a dismissal SHALL release it. The upload's status record SHALL say that the file is kept with the save's reference.

#### Scenario: A failed file save pins its staged file

- **WHEN** a covered Evidence save with a fetched file fails after staging the file
- **THEN** the file stays available as a pinned hold named by the kept row
- **AND** the hold does not count against the session's hold quota

#### Scenario: A redeem releases the pinned file

- **WHEN** the agent redeems the row and the save commits
- **THEN** the pinned hold is released

### Requirement: A kept row drops its signed links after the grace

A `kept` or `failed` row SHALL drop its signed download links when its grace ends. A redeem of such a row SHALL ask for the file again. An open receipt SHALL keep its links.

#### Scenario: A link not fetched within the grace asks for the file again

- **WHEN** a kept row names a signed link that was not fetched before the grace ended
- **THEN** the row no longer holds the link
- **AND** its redeem asks the agent to attach the file again

### Requirement: Kept inputs are bounded per scope

Each caller scope SHALL have a row cap and a byte cap for kept rows, set by configuration and separate from the open-save caps. The byte cap SHALL count stored arguments and pinned file bytes. At either cap the service SHALL keep nothing new, count the event and reply "Not saved: <reason>. Your input was not kept", naming the cap.

#### Scenario: A full scope keeps nothing new

- **WHEN** a scope has reached its kept row cap
- **AND** another covered save is refused
- **THEN** the reply says that the input was not kept and names the cap
- **AND** the intake holds no new row

#### Scenario: Kept rows do not block queueing

- **WHEN** a scope has reached its kept caps
- **AND** an eligible busy save arrives
- **THEN** the intake queues it

### Requirement: Keeping an input fails open within a bound

The kept write SHALL have its own wait bound within the write budget. A write that misses the bound SHALL reply `kept: unavailable` with "Evermatter could not keep your input this time", and the service SHALL count the miss.

#### Scenario: A kept write that misses its bound says so

- **WHEN** the intake cannot take the kept write within its bound
- **THEN** the reply carries `kept: unavailable` and the refusal
- **AND** the service counts the miss

### Requirement: Kept content lasts until the owner dismisses it

A `kept` row, a superseded row and a `failed` row SHALL keep their arguments until they are applied or the owner dismisses them, with no time limit. Dismissal SHALL delete the row and release its pinned files. Owner lists SHALL show `kept` and superseded rows with the failed saves.

#### Scenario: An unanswered kept row stays

- **WHEN** a kept row is neither redeemed nor dismissed for a month
- **THEN** it still holds its full arguments

#### Scenario: Dismissal removes the content

- **WHEN** the owner dismisses a kept row that pins a file
- **THEN** the row is gone and the pinned file is released

#### Scenario: Owner review lists kept rows

- **WHEN** a scope has a kept row and a superseded row
- **THEN** `evermatter intake list` and the queued-write review list both with their references

## MODIFIED Requirements

### Requirement: The intake stays off the uncontended path

On the contention path, uncontended saves SHALL skip intake storage except for retries, notices, legacy indexes and `kept` rows. If the service cannot check for an earlier claim, it SHALL allow retry and report an unknown commit outcome. Pre-dispatch admission SHALL record a receipt before dispatch.

After setup, an idle drainer SHALL preserve vault identities and check for saves at most once every few minutes. It SHALL write only for bounded index, capacity and input maintenance.

#### Scenario: An unreadable intake store does not block an ordinary save

- **WHEN** startup did not establish claim coverage
- **AND** a subsequent private path check establishes that the intake database is absent
- **AND** the owner sends an eligible save while the boundary is free through the contention path
- **THEN** the save commits as it would without the intake

#### Scenario: An idle legacy store defers the retry index build

- **WHEN** a service starts on a legacy store with retained failures and no open saves
- **AND** pre-dispatch admission is off
- **THEN** startup does not scan the failures or write to the intake
- **AND** the first eligible save prepares the retry indexes and checks the retained failures before it can execute

#### Scenario: An uncontended refusal is kept

- **WHEN** the boundary is free and a covered save is refused for its arguments
- **THEN** the intake holds a `kept` row for it
- **AND** no queued receipt exists for it

### Requirement: A save its arguments condemn is refused, not queued

Before the intake accepts a save, the serving process SHALL apply the argument-only checks that exist for it: compact observation metadata, an episode recap's own validation, and the argument rules of `record_memory` and `plan_memory`. A save that one of them refuses SHALL get that refusal at once, SHALL be kept and SHALL NOT be queued, also when the egress filter faults. A refusal that reads vault state SHALL stay at the replay, except the declared value refusal defined below.

#### Scenario: An oversized recap behind the queue is refused at once

- **WHEN** an owner sends an `episode_memory` record whose decided item exceeds its size cap
- **AND** earlier saves are still queued
- **THEN** the call returns `EPISODE_TOO_LARGE` with a kept reference
- **AND** the intake queues only the earlier saves and keeps the refused recap as a `kept` row

#### Scenario: An edit of a page that a queued save creates still queues

- **WHEN** an owner sends an edit of a page that a queued save will create
- **AND** that queued save has not been applied yet
- **THEN** the edit is queued behind it, not refused for the missing page

#### Scenario: An argument refusal comes back when the egress filter faults

- **WHEN** an owner sends a `record_memory` call whose arguments its action refuses
- **AND** earlier saves are still queued
- **AND** the terminal egress filter faults
- **THEN** the call returns that refusal
- **AND** the intake queues only the earlier saves and keeps the refused call as a `kept` row

### Requirement: Unsettled saves stay on every reply until their state settles

Every recall reply, and every reply to a save the intake admits, to an owner caller with unsettled saves SHALL carry an `unsettled_writes` block, read within 100 ms. It SHALL list the caller's queued saves past the intake wait, failed saves and `kept` rows past their grace, each with its reference and title or sending tool, led by one sentence the agent can repeat to the user. A save SHALL leave the block only when applied, superseded, settled or dismissed. The service SHALL record no delivery.

#### Scenario: A failed save stays on every reply until it is dismissed

- **WHEN** a queued edit fails because its page changed
- **AND** the login that sent it then recalls and saves twice
- **THEN** each of those replies starts with its own outcome and names the failed edit with its reference in `unsettled_writes`
- **AND** the block leads with a sentence such as "1 save from earlier is not confirmed: <title>. Check it with the queued-write review before you tell the user it is saved."
- **AND** after the owner dismisses the failed edit, the next reply carries no `unsettled_writes` block

#### Scenario: A reply that does not arrive loses nothing

- **WHEN** a reply that carries `unsettled_writes` times out before it reaches the caller
- **THEN** the caller's next reply names the same unsettled saves

#### Scenario: A queued save is named until it applies

- **WHEN** a login's save is still queued after its reply returned the receipt and the intake wait has passed
- **THEN** that login's replies name it in `unsettled_writes`
- **AND** once it is applied, the replies no longer name it

#### Scenario: A kept row is named until it is redeemed

- **WHEN** a login's kept row is past its grace
- **THEN** that login's replies name it with "Not saved earlier: <title>" and its reference
- **AND** once a redeem applies it, the replies no longer name it

#### Scenario: Many unsettled saves stay bounded

- **WHEN** a login has more unsettled saves than the block lists
- **THEN** the block lists the bounded number and gives the totals of queued, failed and kept saves

#### Scenario: An unreadable intake is not reported as settled

- **WHEN** the intake store cannot be read within 100 ms during a recall or a save, or the issuer cannot confirm the login of a caller with unsettled saves
- **THEN** the reply marks `unsettled_writes` unknown instead of omitting it
- **AND** it names no save

#### Scenario: Replays and delegated sessions do not see the block

- **WHEN** the drainer replays a queued save, or a delegated session of the owner recalls or saves
- **THEN** that reply carries no `unsettled_writes` block and changes nothing that a later reply shows

### Requirement: The unsettled block names how to clear a failed save

When the caller has failed or kept saves, the `unsettled_writes` block SHALL name how to clear each one. A `kept` row and a `failed` row with `committed: false` SHALL name the complete `redeem_save` call. A row marked outcome unknown SHALL tell the agent to check whether the save landed and then to prepare the owner's settlement. Every row SHALL also name `evermatter intake dismiss <ref>` on the machine that hosts the vault as the owner's way to drop it.

#### Scenario: A login with a failed save learns how it is cleared

- **WHEN** a login's queued edit has failed with `committed: false`
- **THEN** that login's replies name the `redeem_save` call for it
- **AND** they name `evermatter intake dismiss <ref>` on the machine that hosts the vault

#### Scenario: A row with an unknown outcome names the owner's settlement

- **WHEN** a login's save is marked outcome unknown
- **THEN** that login's replies tell the agent to check whether it landed and to prepare the owner's settlement
- **AND** they name no `redeem_save` call for it
