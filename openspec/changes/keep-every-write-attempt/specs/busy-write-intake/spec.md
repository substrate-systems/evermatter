## ADDED Requirements

### Requirement: A refused covered save keeps its input

When the service refuses a covered save after authorization, on any cell, Cloud included, it SHALL keep the save's full arguments as one `kept` row before it replies. Typed wire and translate refusals SHALL count. It SHALL keep nothing for an authority refusal (credential, owner check, session grant, egress, Cloud read-only), a delegated session, or a Records refusal that wrote a held candidate. Stored arguments SHALL NOT carry a session credential.

#### Scenario: A refused typed call is kept after authorization only

- **WHEN** the owner calls `create_note` with a field that the tool does not take
- **THEN** the intake holds a `kept` row with the full arguments
- **AND** the same call sent with an invalid credential is refused with nothing kept

#### Scenario: A translate refusal is kept

- **WHEN** the owner calls a typed write tool with arguments that pass its wire model and fail its translation
- **THEN** the reply carries the refusal and a kept reference
- **AND** the intake holds a `kept` row with the full arguments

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

#### Scenario: A Records refusal that holds a candidate writes no row

- **WHEN** the vault is idle and the owner sends `add_record` with a value that the collection's schema refuses
- **AND** holding is on, as it is by default
- **THEN** the reply names the held candidate and its resume
- **AND** the intake holds no row for the call

### Requirement: One writer records each exit of a covered save

The write-intake seam SHALL record every synchronous outcome of a covered save, because only it knows whether the save queued, whether authority refused it, whether it runs as a replay and whether the caller still waits. It SHALL write no row for a busy refusal that the absorb loop retries, for a busy save that the intake queues, or for any exit of an intake replay. A covered call that leaves with a proven full apply SHALL write no row.

#### Scenario: An absorbed busy retry leaves no row

- **WHEN** a covered save meets a busy store
- **AND** the store frees within the inline absorb
- **THEN** the save commits
- **AND** the intake holds no row for it

#### Scenario: A queued busy save that commits leaves no kept row

- **WHEN** the store is busy and the owner sends an eligible keyed save while the drainer runs
- **AND** the save commits inside W
- **THEN** the intake queued the save and holds no `kept` row for it

#### Scenario: A withdrawn save is one kept row

- **WHEN** a queued save is withdrawn at the end of W
- **THEN** the intake holds one `kept` row for it, the queued row itself
- **AND** no second row exists for the attempt

#### Scenario: A failed replay keeps no second row

- **WHEN** the drainer replays a queued save and the replay is refused
- **THEN** the intake holds only that save's failed row

### Requirement: Covered operations declare custody, effect and targets as data

Each covered operation SHALL declare on its operation entry that it keeps its input, its effect kind (`create`, `append` or `update`) and its target fields. An `update` entry SHALL also declare each guard argument as a path, with how its value is read and which arguments writing it replaces. The service SHALL derive the covered saves, their target keys, their target check and the redeem guard from those entries, with no second list of commands, kinds, fields or guards in code.

#### Scenario: An operation entry decides custody

- **WHEN** an operation entry declares custody
- **THEN** a refused save of that operation is kept
- **AND** a refused save of an operation without custody keeps today's refusal

#### Scenario: An operation entry decides which argument guards a redeem

- **WHEN** a covered `update` entry declares the path `operation.expected_hash` as its guard, read as a page's content hash
- **THEN** a redeem of that operation's kept row writes the recorded content hash into `operation.expected_hash`
- **AND** no code outside the entry names that operation for the redeem guard

#### Scenario: An operation entry decides how its target is checked

- **WHEN** an operation entry declares the effect kind `append`
- **THEN** the target check of that operation looks for the exact appended entry

### Requirement: A refused save's reply names its kept reference

The reply to a refused covered save SHALL lead with "Not saved: <reason>. Your input is kept as <ref>." It SHALL carry `kept` with that reference and the complete `review.redeem_save` call, which for an edit that named its row by a key alone leaves the `record` or `plan_item` override to fill with the row's current `id`. It SHALL NOT say that the save was saved or queued. Codes, request ids and the row's state SHALL go in the diagnostics part.

#### Scenario: A note refusal on an idle vault names the kept input

- **WHEN** the owner sends a `create_note` call that its schema refuses
- **AND** no other save is waiting
- **THEN** the reply leads with "Not saved:", the reason and a reference
- **AND** the reply carries `kept` with that reference and a complete `review.redeem_save` call

### Requirement: Identical refusals share one row and a told row waits out a grace

Identical refused calls from one caller scope SHALL share one row, which counts the attempts and keeps the latest refusal. A row whose reference a reply gave SHALL stay out of `unsettled_writes` and the notice for 600 s after its latest refusal. A row written after the caller stopped waiting SHALL get no grace. A row SHALL then appear in both until it is applied, superseded or dismissed.

#### Scenario: Identical refusals share one row

- **WHEN** the owner sends the same refused call twice
- **THEN** the intake holds one `kept` row with an attempt count of 2
- **AND** both replies name the same reference

#### Scenario: A kept row is named once the grace ends

- **WHEN** 600 s pass after a kept row's latest refusal and nobody redeems, supersedes or dismisses it
- **THEN** the sending login's next replies name it in `unsettled_writes`
- **AND** a row redeemed within the 600 s is never named

#### Scenario: A refusal or busy answer inside the budget waits out the grace

- **WHEN** a queued save's replay refuses it inside W, or the call answers busy
- **THEN** the reply names the refusal or the busy answer, the reference is in the reply, and the row is marked told
- **AND** the row counts in `unsettled_writes` and the notice only after 600 s

#### Scenario: A row written after the caller stopped waiting has no grace

- **WHEN** a save that answered "Not confirmed yet" then fails in the serving process's drainer
- **THEN** the sending login's next reply carries the notice for it, because the drainer updates the counts on its own transition

### Requirement: A busy save that the intake cannot queue is kept

A busy covered save that the intake does not queue SHALL be kept as a `kept` row: a save with no idempotency origin or with signed-link files, an operation that does not queue when busy, and a process with no drainer. The busy Records declared-value refusal SHALL be kept and SHALL hold no candidate. A busy save that the intake queues SHALL stay queued only for the answer budget.

#### Scenario: An unkeyed busy save is kept

- **WHEN** the store is busy and the owner sends a covered save with no idempotency key from the CLI
- **THEN** the reply leads with "Not saved:" and names a kept reference
- **AND** the intake holds the save's full arguments

#### Scenario: A busy declared-value refusal is kept

- **WHEN** the store is busy and the owner sends a Records value that the collection does not declare
- **THEN** the call returns that refusal with a kept reference
- **AND** the save is not queued and no candidate is held

### Requirement: A covered save answers within the answer budget

In the serving process, a covered save SHALL answer with its own outcome within the answer budget W from entry: applied, refused with its reason, or busy. W SHALL be configuration, 1000 ms by default. After the inline absorb the save SHALL queue and free its tool worker while the call awaits settlement. A success SHALL be rendered from the replay's full result under the caller's own request.

#### Scenario: An edit by row id commits inside the budget

- **WHEN** no save is queued and the store frees within W of entry
- **AND** the owner sends `edit_record` naming the row by its versioned row id
- **THEN** the reply is the edit's own success reply, within W of entry
- **AND** it names no reference to poll

#### Scenario: A record added inside the budget gets the full reply

- **WHEN** the owner sends a busy `add_record` that queues
- **AND** its replay commits within W of entry
- **THEN** the reply is the full `add_record` reply, as a direct call gives
- **AND** the caller's own egress filter, not the replay's, shapes it

#### Scenario: A refusal inside the budget is the reply

- **WHEN** a queued save's replay refuses it within W of entry
- **THEN** the reply leads with "Not saved:", the reason and the kept reference

#### Scenario: The inline absorb never outlasts the budget

- **WHEN** the intake wait is longer than W and a covered save meets a busy store
- **THEN** the absorb ends no later than W
- **AND** the save is answered within W of entry, applied, refused or busy

#### Scenario: Stdio and the CLI do not wait

- **WHEN** a covered save meets a busy store on stdio or the CLI
- **THEN** it returns the busy refusal at once with its content kept
- **AND** its reply carries no notice

#### Scenario: Early receipts mode takes the budget

- **WHEN** early receipts mode is on
- **THEN** every covered save queues before dispatch and takes the same budget and ceiling

### Requirement: A busy answer is a refusal that keeps the input

A save that cannot commit inside W SHALL answer with the existing MCP refusal envelope and no new field: `error.code` `COLLECTION_STORE_BUSY` and `error.message` "Not saved: Evermatter is busy. Your input is kept." The kept reference SHALL be in diagnostics. The producer SHALL state its wait as `retry_after_ms`, from 1000 to 30000 ms. The reply SHALL NOT call the save queued or accepted.

#### Scenario: A hold longer than the budget answers busy

- **WHEN** a store hold lasts longer than W
- **AND** the owner sends a covered save through MCP
- **THEN** within W plus the kept-write bound the reply is the refusal with `error.code` `COLLECTION_STORE_BUSY` and the message "Not saved: Evermatter is busy. Your input is kept."
- **AND** the message names no wait, no queue and no reference
- **AND** the intake holds one `kept` row with the save's full arguments, and the reference is in diagnostics

#### Scenario: The refusal seam adds the retry and its hint

- **WHEN** a busy answer carries `retry_after_ms` of 4200
- **THEN** `agent_refusal.reply` sets `error.retry` to the same tool with `after_s` of 5 and no arguments
- **AND** it appends "Try again in about 5 seconds." once, and the producer wrote no number into the message

#### Scenario: A busy row is redeemable

- **WHEN** a save answered busy and its row is `kept`
- **THEN** `review.redeem_save` with the row's reference runs the save once, under the command's own guards
- **AND** a busy refusal of that redeem returns the row to `kept` and queues nothing

#### Scenario: A busy answer at a cap says the input was not kept

- **WHEN** the scope holds as many kept rows as its cap allows
- **AND** a covered save meets a hold longer than W
- **THEN** the reply is the busy refusal with "Your input was not kept, because" and the cap
- **AND** it carries the same retry, which the agent sends again with the same arguments

### Requirement: An identical resend settles its kept row

A covered save that commits SHALL close a `kept` row of its own caller scope with the same command and argument digest as applied, and clear that row's arguments, found by one point lookup on that key. A save to the same target with other arguments SHALL supersede the row instead. A resend that is refused again SHALL change only the row's attempt count.

#### Scenario: A resend after a busy answer settles the row

- **WHEN** a save answered busy and its row is `kept`
- **AND** the owner sends the identical call and it commits
- **THEN** the row closes as applied with its arguments cleared
- **AND** the next reply names no unsettled save for it

#### Scenario: The same target with other content supersedes

- **WHEN** a save answered busy and its row is `kept`
- **AND** a later save to the same target with other arguments commits
- **THEN** the row is superseded and keeps its arguments

### Requirement: A save answers busy at once when waiting cannot help

Each client login SHALL hold at most 2 waits and the process at most 64. A covered save SHALL answer busy at once, without waiting, when the cap for its login or the process is full, or when the boundary has been held longer than W. It SHALL keep its input and queue nothing. A wait SHALL hold no tool worker, so waiting saves never stop reads.

#### Scenario: A save past the cap answers at once and reads still answer

- **WHEN** four client logins each have two covered saves waiting
- **AND** one of them sends a third covered save
- **THEN** the third save answers busy at once and its row is `kept`
- **AND** reads from every client still answer

#### Scenario: A save past the cap is not queued

- **WHEN** a covered save answered busy because of a cap
- **THEN** the intake holds it as a `kept` row and not as a queued one
- **AND** the drainer applies nothing for it after the hold ends

#### Scenario: A long-held boundary answers without waiting

- **WHEN** the boundary has been held for longer than W
- **AND** the owner sends a covered save
- **THEN** the call answers busy without waiting

#### Scenario: One login's excess does not take another's waits

- **WHEN** one login sends covered saves faster than its cap lets it wait
- **AND** another login sends one covered save
- **THEN** the other login's save waits inside its own cap and answers applied when the store frees within W

### Requirement: A queued save is withdrawn when its budget ends

When W ends and a queued save's store request has not started, the seam SHALL withdraw its row under the drainer's condition by one conditional update on state and generation, from `queued` to `kept`, and every call that waits on the row SHALL answer busy. The drainer SHALL apply a row only from `queued`, so it never applies a withdrawn row.

#### Scenario: A save still queued at the end of the budget is withdrawn

- **WHEN** a hold keeps the boundary longer than W and a save is queued behind it
- **THEN** the call answers busy within W plus the kept-write bound and its row is `kept`
- **AND** after the hold ends the drainer applies nothing, and the vault holds no write for that save

#### Scenario: A replayed row is withdrawn the same way

- **WHEN** a replay was refused for contention and its row returned to `queued`
- **AND** W ends before the next attempt starts
- **THEN** the seam withdraws the row, and the call answers busy

#### Scenario: Two calls on one row both answer busy

- **WHEN** a resend with the same identity joins a waiting save's row
- **AND** W ends with the row still queued
- **THEN** both calls answer busy, and one `kept` row exists

### Requirement: A started save is waited for up to a ceiling

When W ends after a covered save's store request started, the call SHALL wait for that request's end until the ceiling C from entry, 3000 ms by default and configurable. An outcome inside C SHALL be the reply. Past C the reply SHALL lead with "Not confirmed yet" and name the open receipt, and its outcome SHALL reach the caller's next call. A started request SHALL NOT be withdrawn.

#### Scenario: A request that ends between the budget and the ceiling is answered

- **WHEN** a covered save's store request started before W ended
- **AND** it commits after W and before C
- **THEN** the reply is the save's own success reply

#### Scenario: A request that outlives the ceiling answers not confirmed yet

- **WHEN** a covered save's store request is still running at C
- **THEN** the reply leads with "Not confirmed yet" and carries a `queued_write.ref`
- **AND** the next call carries its outcome once it settles

#### Scenario: A drainer claim that wins the race is waited for

- **WHEN** the drainer claims a row as W ends
- **THEN** the conditional update misses and the row is not withdrawn
- **AND** the call waits for that request until C

### Requirement: No covered save applies after its call answered refused or busy

No covered save SHALL apply after its call answered anything other than applied, "Not confirmed yet", or the bare `MUTATION_ACKNOWLEDGEMENT_PENDING` refusal where no receipt exists. A call that ends with no answer, because its client left or its process died, SHALL leave its row queued for the drainer, and a resend with the same identity SHALL join that row.

#### Scenario: A released hold applies nothing for a busy answer

- **WHEN** a covered save answered busy while a hold lasted
- **AND** the hold ends and the drainer runs
- **THEN** the vault holds no write for that save

#### Scenario: A client that leaves leaves its row to the drainer

- **WHEN** a client's connection ends while its save waits
- **THEN** the row stays queued and the drainer applies it
- **AND** a resend with the same identity joins that row and runs nothing

### Requirement: A row with a live waiter retries when the boundary frees

The drainer SHALL retry a queued row that a call waits on as soon as the boundary frees, not on its exponential backoff, because the backoff's 1 s floor alone would spend W. A row with no waiter SHALL keep the backoff.

#### Scenario: A hold that ends inside the budget lets the save commit inside it

- **WHEN** the drainer's earlier attempt on a waiting save was refused for contention
- **AND** the hold ends 300 ms into the save's budget
- **THEN** the save commits inside W with no backoff wait

#### Scenario: A row with no waiter keeps the backoff

- **WHEN** a queued row has no waiting call and its attempt was refused for contention
- **THEN** the drainer retries it on its exponential backoff

### Requirement: Explicit heavy work keeps its progress receipts

A fetched multi-file Source batch and a file upload SHALL keep their progress receipts and upload custody. The answer budget SHALL NOT apply to them. They are the explicit heavy work population of the ordinary warm write latency target.

#### Scenario: A multi-file Source batch still answers with its receipt

- **WHEN** the owner sends a fetched multi-file Source batch
- **THEN** the reply is its progress receipt, as `unify-durable-write-receipts` defines
- **AND** the answer budget neither withdraws nor refuses the batch

### Requirement: One settler settles each open receipt

The seam SHALL write an uncertain save's open receipt before it marks the store request abandoned, then check whether the request finished. While the receipt's request still runs here, the receipt SHALL hold the queue's head. A late commit SHALL settle the receipt as applied. A late uncommitted refusal SHALL settle nothing and leave the receipt to the drainer, whose replay under the same identity is safe. Every settlement SHALL be conditional on the row's state and generation.

#### Scenario: A late refusal leaves the receipt to the drainer's replay

- **WHEN** a covered save answered "Not confirmed yet" past its ceiling
- **AND** the store later refuses it uncommitted
- **THEN** the drainer replays the save under its original identity
- **AND** the receipt ends applied, or `failed` with `committed: false` and the full arguments
- **AND** no second row exists for the attempt

#### Scenario: A request that finishes during the receipt write is settled by the caller

- **WHEN** the store request finishes after the receipt is written and before the request is marked abandoned
- **THEN** the caller settles the receipt with that outcome
- **AND** the request writes no row of its own

#### Scenario: A receipt whose request still runs holds the head

- **WHEN** an open receipt's store request still runs in this process
- **AND** saves are queued behind the receipt
- **THEN** the drainer replays nothing until the request ends
- **AND** a save behind it is withdrawn when its W ends and answers busy

#### Scenario: A late commit and the drainer settle the receipt once

- **WHEN** the drainer claims an open receipt while its store request commits
- **THEN** the save is written once
- **AND** the receipt settles once as applied, and the losing settlement changes nothing

### Requirement: A refusal after a caller without a receipt stopped waiting is kept

Where a caller got `MUTATION_ACKNOWLEDGEMENT_PENDING` without a receipt, a later uncommitted refusal SHALL be kept. A keyed save's claim site SHALL write the `kept` row only when the store request is marked abandoned. A completion hook after the request finishes SHALL write it when abandonment races that site, and for unkeyed saves. Both SHALL write through the same upsert, so a second write changes nothing. A late commit SHALL keep nothing.

#### Scenario: A keyed refusal after the call answered pending is kept

- **WHEN** a keyed covered save on the CLI returns `MUTATION_ACKNOWLEDGEMENT_PENDING`
- **AND** the store worker later refuses it uncommitted
- **THEN** the intake holds one `kept` row with the save's full arguments

#### Scenario: An unkeyed refusal after the call answered pending is kept

- **WHEN** an unkeyed covered save on the CLI returns `MUTATION_ACKNOWLEDGEMENT_PENDING`
- **AND** the store worker later refuses it uncommitted
- **THEN** the completion hook writes a `kept` row with the save's full arguments

#### Scenario: A commit after the call answered pending keeps nothing

- **WHEN** a covered save returns `MUTATION_ACKNOWLEDGEMENT_PENDING` and later commits
- **THEN** the intake holds no `kept` row for it

#### Scenario: A claim that the absorb loop deletes writes no row

- **WHEN** the absorb loop deletes a claim after a busy refusal and runs the same call again
- **THEN** the claim site writes no row

### Requirement: A keyed save's claim carries its arguments until its outcome is known

A keyed covered save SHALL store its arguments, up to 4 MiB, and its receipt vault root on its idempotency claim when the claim is inserted. The terminal update SHALL clear both. One idempotency identity SHALL NOT have both an open receipt and a `kept` row.

#### Scenario: A committed keyed save leaves no arguments

- **WHEN** a keyed covered save commits
- **THEN** its claim's terminal record holds no arguments and no receipt vault root
- **AND** the intake holds no row for it

### Requirement: An unknown outcome is checked, then kept for the owner

`MUTATION_OUTCOME_UNKNOWN` SHALL first take the target check of the operation's effect kind. A match SHALL settle the row as applied and keep its arguments. A create whose target is missing within the sweep window SHALL be `failed` with `committed: false`. Every other case SHALL be a `failed` row marked outcome unknown, with its arguments, that no redeem runs. Its reply SHALL lead with "Not confirmed:" and name the title.

#### Scenario: An unknown edit whose fields match settles as applied

- **WHEN** a covered edit ends with `MUTATION_OUTCOME_UNKNOWN` at the seam
- **AND** every field it sent holds exactly the sent value
- **THEN** the row is applied, marked inferred, and keeps its arguments

#### Scenario: An unknown append waits for the owner

- **WHEN** a covered append ends with `MUTATION_OUTCOME_UNKNOWN`
- **AND** its target does not hold the exact appended entry
- **THEN** the reply leads with "Not confirmed:" and names the title
- **AND** the intake holds a `failed` row marked outcome unknown with the full arguments
- **AND** `review.redeem_save` on its reference is refused and names the owner's settlement

### Requirement: A dead-owner sweep finds claims whose process died

The serving process SHALL sweep at start and every 30 s, in bounded batches; with no serving process, the next writer process SHALL sweep once at start. The sweep SHALL read only `executing` claims whose owner lock is provably free. It SHALL skip intake replay claims and claims that an open receipt or a `redeeming` row names. For each claim it SHALL write the intake row, then apply the retry path's transition, then clear the claim's arguments and links.

#### Scenario: A live owner's claim is left alone

- **WHEN** a claim is `executing` and its owner lock is held
- **THEN** the sweep writes nothing for it

#### Scenario: An intake replay claim is left to the drainer

- **WHEN** a claim in the intake namespace is `executing` and its process died
- **THEN** the sweep writes nothing for it

#### Scenario: A sweep cut short resumes without a second row

- **WHEN** a sweep wrote a claim's intake row and stopped before it changed the claim
- **THEN** the next sweep applies the transition and clears the arguments
- **AND** the intake still holds one row for the claim

#### Scenario: A resend after the sweep gets the retry path's answer

- **WHEN** the sweep has settled a claim
- **AND** the caller resends the same call with the same key
- **THEN** the reply is the answer that the retry path gives for that claim

### Requirement: The sweep settles a claim by evidence, then target, then the owner

The sweep SHALL check commit evidence first, with the invocation's own check; verified evidence SHALL write `applied` with no arguments. Otherwise the target check of the effect kind SHALL apply: a match writes `applied`, marked inferred, with its arguments; a create whose target is missing within the sweep window writes `failed` with `committed: false`; anything else is outcome unknown. The window SHALL be the mutation timeout plus two sweep intervals.

#### Scenario: A commit with evidence settles as applied

- **WHEN** a keyed save's process dies after its commit receipt is written and before its terminal update
- **THEN** the sweep writes an `applied` row with no arguments

#### Scenario: An update whose fields match keeps its arguments

- **WHEN** a keyed update's process dies and no commit evidence verifies
- **AND** every field it sent holds exactly the sent value
- **THEN** the sweep writes an `applied` row marked inferred, with the full arguments

#### Scenario: A missing create inside the window is redeemable

- **WHEN** a keyed create's process dies before its commit
- **AND** the sweep reads the claim within the sweep window and finds no target
- **THEN** the intake holds a `failed` row with `committed: false` and the full arguments
- **AND** `review.redeem_save` on its reference runs the create

#### Scenario: A missing create outside the window waits for the owner

- **WHEN** a keyed create's process died
- **AND** the first sweep runs at start, after the sweep window has passed
- **THEN** the intake holds a `failed` row marked outcome unknown with the full arguments

#### Scenario: An append with no evidence waits for the owner

- **WHEN** a keyed append's process dies and no commit evidence verifies
- **AND** its target does not hold the exact appended entry
- **THEN** the intake holds a `failed` row marked outcome unknown with the full arguments

### Requirement: Snapshot checks run before queueing

Before a Records or store-owned Planning save queues, the service SHALL check unknown and required fields and the named row and its stated version against the served snapshot, except on a Cloud cell whose switch is off. It SHALL refuse only when a snapshot is served and no open save in any scope could change the answer. A save adding fields or a collection SHALL count as a declaration change, and a save naming the row as a change of its stated version. Each refusal SHALL keep the save.

#### Scenario: An unknown field behind the queue is refused at once

- **WHEN** earlier saves are queued and none of them changes the collection's declaration
- **AND** the owner sends `add_record` with a field that the collection does not declare
- **THEN** the call returns that refusal with a kept reference
- **AND** the save is not queued

#### Scenario: An edit of a row that does not exist is refused at once

- **WHEN** earlier saves are queued
- **AND** the owner sends `edit_record` naming, by a versioned row id or `{record_id, item_version}` JSON text, a row that the snapshot does not hold
- **THEN** the call returns `ITEM_NOT_FOUND` with a kept reference
- **AND** the save is not queued

#### Scenario: A stated stale version is refused at once

- **WHEN** earlier saves are queued and none of them names the row
- **AND** the owner sends `edit_record` with a versioned row id, or `{record_id, item_version}` JSON text, whose version the snapshot shows changed
- **THEN** the call returns `STALE_ITEM` with the current id and a kept reference
- **AND** the save is not queued

#### Scenario: A queued add with new fields lets a save that uses them queue

- **WHEN** a queued `add_record` declares a new field through `new_fields`
- **AND** the owner sends an `add_record` that sets that field
- **THEN** the save queues and is not refused for an unknown field

#### Scenario: A save with no served snapshot is checked at replay

- **WHEN** no snapshot is served for the collection
- **AND** the owner sends a busy `add_record` without a required field
- **THEN** the save queues
- **AND** its replay refuses it, and the row keeps its content

### Requirement: `review.redeem_save` runs a kept save with its corrections

`manage_memory` SHALL take `review.redeem_save` with `ref` and `overrides`, under a receipt read's scope check. It SHALL merge the overrides into the stored arguments, drop fields set to null and validate the merged call with the tool's own rules. It SHALL dispatch the call through `invoke_command` as the target command, under that command's authorization, read-only guard and egress filter, as a keyed save that never queues. A success SHALL close the row; a refusal SHALL return it to `kept`.

#### Scenario: A redeem with a correction commits once

- **WHEN** a kept `add_record` failed because one value has the wrong type
- **AND** the agent calls `review.redeem_save` with the reference and the corrected value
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

#### Scenario: A redeem passes the target command's own guards

- **WHEN** the caller's login no longer holds the grant that a kept save's command needs
- **AND** the agent redeems that row
- **THEN** the target command's authorization refuses the redeem
- **AND** nothing is written and the row is unchanged

#### Scenario: A busy redeem queues nothing

- **WHEN** the store is busy and the agent redeems a kept row
- **THEN** the reply says that the store is busy and to send the same redeem again
- **AND** the row is `kept` and the intake holds no queued copy of the call

### Requirement: A kept row is redeemed at most once

Only one redeem of a row SHALL run at a time, under an identity derived from the reference and the overrides. The same redeem sent again SHALL return the first outcome. Another redeem of the row while one runs SHALL get a retryable busy refusal. A redeem of an `applied` row, other than its own, SHALL write nothing and report `mutated: false`. A dismissed, unknown or foreign reference SHALL get one not-found answer. A superseded row SHALL stay redeemable, under the redeemed-edit version rule.

#### Scenario: The same redeem sent twice writes once

- **WHEN** the agent sends the same `review.redeem_save` call twice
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

- **WHEN** a later save superseded a kept row that appends an entry
- **AND** the agent redeems the kept row
- **THEN** the redeem runs the kept content

### Requirement: A redeemed edit applies only to the version it was kept on

An `update` row SHALL record its resolved target and guard values. A redeem that resolves to that target SHALL send them in the entry's guard paths, dropping what each written path replaces, or check them just before dispatch where the leaf has no guard; one that resolves to another row SHALL run as a new edit of it. The redeem SHALL be refused when the target changed since, when the overrides state another version of the target, or when no value was recorded and the target exists.

#### Scenario: A redeem of an edit whose target changed refuses

- **WHEN** a kept `edit_record` sets a row's `status`
- **AND** another save changed that row after the edit was kept
- **AND** the agent redeems the kept edit
- **THEN** nothing is written and the reply shows the row's current `status`
- **AND** it says that a new edit with the wanted values closes the kept row

#### Scenario: A new edit closes the row that the redeem refused

- **WHEN** a redeem was refused because the target changed
- **AND** the agent sends a new `edit_record` to the same row, and it commits
- **THEN** the kept row is superseded and leaves `unsettled_writes`

#### Scenario: Overrides that name the same row in another form keep the guard

- **WHEN** a kept `edit_record` named its row by a versioned id, and another save changed the row since
- **AND** the redeem's overrides name the same row by `{record_id, item_version}` JSON text of the recorded version
- **THEN** the redeem resolves the same row, sends the recorded version as its guard, and writes nothing

#### Scenario: Overrides that name another row run as a new edit of it

- **WHEN** the redeem's overrides name a different row than the kept edit's, by that row's versioned id
- **THEN** the redeem commits on that version as a new edit would
- **AND** the kept row stays

#### Scenario: A kept relation acceptance holds to the page it was kept on

- **WHEN** a kept acceptance of a review item named it by its id, and the source page changed after it was kept
- **AND** the agent redeems it
- **THEN** the redeem sends the recorded page hash in place of the id, writes nothing and keeps the row

#### Scenario: Overrides that send another guard value are refused

- **WHEN** a kept `edit_record` named its row by a versioned id, and another save changed the row since
- **AND** the redeem's overrides send the row's current versioned id
- **THEN** the redeem writes nothing and says that the row changed after the save was kept and that a new edit closes the kept row
- **AND** the reply does not tell the agent to retry with the current id

#### Scenario: A coarse guard refuses after any change in its collection

- **WHEN** a kept `bulk_upsert` holds its `expected_container_hash`
- **AND** another save changed a different row of that collection since
- **THEN** the redeem writes nothing and shows the refusal for a changed target
- **AND** a new `bulk_upsert` to that collection that commits supersedes the kept row

#### Scenario: A redeem of an edit whose target is unchanged commits

- **WHEN** a kept edit's target has not changed since the edit was kept
- **AND** the agent redeems it with a corrected value
- **THEN** the edit commits on that version of the target

### Requirement: A redeem never turns a key into a version

A kept edit that named its row by a key alone, such as a record id, stated no version. Its `kept.redeem` SHALL leave the `record` or `plan_item` override for the agent to fill with the row's current `id`, which the key refusal points to and `query_records` returns. The redeem SHALL write no version into the call, so a call without that override meets the key refusal again, and it SHALL commit only if the row is unchanged since it was kept.

#### Scenario: The reply leaves the row id for the agent to fill

- **WHEN** an `edit_record` that named its row by its record id is refused and kept
- **THEN** the reply's `kept.redeem` names the `record` override as the slot to fill and says where the row's current `id` is
- **AND** the reply offers no call that still sends the key in `record`

#### Scenario: A redeem with the row's id commits when the row is unchanged

- **WHEN** a kept `edit_record` named its row by its record id, and the row has not changed since
- **AND** the agent redeems it with `record` set to the row's current versioned id
- **THEN** the edit commits on that version

#### Scenario: A redeem without the row's id meets the key refusal again

- **WHEN** the agent redeems that kept edit with no `record` override
- **THEN** the redeem writes no version into the call, the call meets the refusal of a key, and the row stays kept

#### Scenario: A redeem after the row changed writes nothing

- **WHEN** another save changed the row after the edit was kept
- **AND** the agent redeems it with `record` set to the row's current versioned id
- **THEN** nothing is written, and the reply says that the row changed after the save was kept and shows its current values

### Requirement: A refused redeem shows the current values

A redeem refused under the redeemed-edit version rule SHALL write nothing and leave the row as it was. Its reply SHALL say that the target changed after the save was kept and that a new edit closes the row, and SHALL NOT carry the leaf's remedy of retrying with the current id. It SHALL show the current values of the fields that the row sets which the target's read decision and the caller's egress filter both pass, and name each withheld field without its value.

#### Scenario: A withheld field is named without its value

- **WHEN** a redeem is refused because the target changed
- **AND** the caller's read of the target withholds one of the fields that the row sets
- **THEN** the reply names that field as withheld and shows no value for it

### Requirement: The sweep resolves a redeem whose process died

A `redeeming` row SHALL record the redeem key, its owner attempt and its phase: `before_claim` until the redeem's claim is inserted, then `claimed`. Once that owner lock is provably free, the sweep SHALL resolve the row. `before_claim` with no claim SHALL return it to `kept`. A terminal claim SHALL give its outcome. An `executing` claim SHALL follow the claim rule. `claimed` with no claim SHALL be outcome unknown and SHALL NOT return the row to `kept`.

#### Scenario: A redeem that never reached its claim returns to kept

- **WHEN** a redeem's process dies in the phase `before_claim`
- **AND** no claim exists for the redeem
- **THEN** the sweep returns the row to `kept`

#### Scenario: A redeem that finished before its process died is applied

- **WHEN** a redeem's claim holds a committed terminal outcome and the redeeming process died before it updated the row
- **THEN** the sweep closes the row as `applied` and clears its arguments

#### Scenario: A redeem cut short mid-call follows the claim rule

- **WHEN** a redeem's process dies while its claim is `executing`
- **THEN** the sweep settles the row by the commit evidence, then by the target, else as outcome unknown

#### Scenario: A redeem whose claim was pruned waits for the owner

- **WHEN** a `redeeming` row in the phase `claimed` has no claim, because claim retention removed it
- **THEN** the sweep marks the row outcome unknown
- **AND** no redeem runs it again

### Requirement: An agent prepares the owner's settlement or dismissal

Through `decide_review_item`, an agent SHALL prepare the decision `settle` with an outcome of `landed` or `not_landed` for a row marked outcome unknown, or the decision `dismiss` for a kept or failed row, with its reason. Preparing SHALL change nothing else. The reply SHALL give a sentence for the person and a confirmation link bound to the row, its version and the decision, single-use and valid for 24 hours. A Cloud cell SHALL refuse a prepare until its switch is on.

#### Scenario: An agent prepares a settlement

- **WHEN** the agent sends `decide_review_item` with `settle`, `not_landed` and a reason for a row marked outcome unknown
- **THEN** the reply gives a sentence for the person and a confirmation link
- **AND** the row is still marked outcome unknown

#### Scenario: An agent prepares a dismissal

- **WHEN** the agent sends `decide_review_item` with `dismiss` and a reason for a kept row
- **THEN** the reply gives a sentence for the person and a confirmation link
- **AND** the row still holds its arguments

### Requirement: Only the person completes a settlement or dismissal

No MCP tool, REST command or bearer credential SHALL complete a decision. A personal service SHALL complete it on a page that needs a fresh owner browser sign-in and a form post bound to it, and the page SHALL show agent-written and stored values as escaped text. A Cloud cell SHALL complete it only with a gateway confirmation assertion for that row, version and decision. A local install SHALL also offer the `evermatter intake` commands.

#### Scenario: An agent cannot complete a decision

- **WHEN** a caller posts to the confirmation route with an MCP token or a REST key and no browser sign-in
- **THEN** the route refuses the call
- **AND** the row is unchanged

#### Scenario: The person confirms that the save did not land

- **WHEN** the person signs in on the confirmation page and confirms `not_landed` for a row that holds its arguments
- **THEN** the row is `failed` with `committed: false`
- **AND** `review.redeem_save` on its reference runs the save

#### Scenario: The person confirms that the save landed

- **WHEN** the person confirms `landed`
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

### Requirement: A settlement keeps the row's custody

A settlement SHALL keep the row's kept-custody mark, setting and clearing none. For a row written without arguments, the confirmation page SHALL say that the input was not kept, and `not_landed` SHALL leave a `failed` row that says "Input not kept. Send the save again once; this entry closes when it lands." or, with no target key, "Input not kept. Send the save again once; this entry stays until the owner removes it." A redeem of that row SHALL write nothing and say the same.

#### Scenario: A row without arguments settles as not landed

- **WHEN** an outcome-unknown row was written without arguments at a full cap
- **AND** the person confirms `not_landed` on a confirmation page that says the input was not kept and shows no stored arguments
- **THEN** the row is `failed` with `committed: false` and says "Input not kept. Send the save again once; this entry closes when it lands."
- **AND** `review.redeem_save` on its reference writes nothing and says the same

#### Scenario: A settled row counts in the kept caps as before

- **WHEN** the person confirms `not_landed` for an outcome-unknown row that holds its arguments
- **THEN** the kept caps count the `failed` row as they counted the outcome-unknown row

#### Scenario: The local command settles a row

- **WHEN** the owner runs `evermatter intake settle <ref> --landed` on the machine that hosts the vault
- **THEN** the row closes as applied and holds no arguments

### Requirement: A resend closes a settled row without arguments

A crash or outcome-unknown row written without arguments SHALL take its target key from those arguments before they are dropped. The target lookup of a successful covered save SHALL also match a row without arguments that a `not_landed` settlement left, and SHALL supersede it.

#### Scenario: A resend that lands closes a row without arguments

- **WHEN** a `not_landed` row without arguments has a target key
- **AND** the agent sends the save again and it commits
- **THEN** the row is superseded and leaves `unsettled_writes` and the notice

#### Scenario: A row without arguments or target key waits for the owner

- **WHEN** a `not_landed` row without arguments has no target key
- **THEN** it says "Input not kept. Send the save again once; this entry stays until the owner removes it."

### Requirement: A later save to the same target supersedes a kept row

A successful covered save SHALL look up its target key in its own scope with one point lookup on the intake's target index. A match SHALL mark the row superseded: it leaves `unsettled_writes` and the notice, keeps its arguments, stays redeemable and stays in owner review as "a later save wrote the same target". An open kept row named in `unsettled_writes` SHALL say that a later save may already hold it and that the agent checks before it redeems.

#### Scenario: A later row with the same natural key supersedes the kept row

- **WHEN** an `add_record` was kept
- **AND** a later `add_record` to the same collection and natural key commits
- **THEN** the kept row is superseded and leaves `unsettled_writes`
- **AND** owner review still lists it with its arguments

#### Scenario: A missed match stays visible

- **WHEN** a save to the same target commits without finding the kept row
- **THEN** the kept row stays in `unsettled_writes`
- **AND** its entry says that a later save may already hold it and to check before redeeming

### Requirement: Target keys come from results and arguments

A Records save's target key SHALL be the result's collection id with its item key. Another operation's target key SHALL come from its declared target fields. A kept or queued row's target key SHALL be computed from its arguments when the row is written. When the item key cannot be derived, the row SHALL keep only its target collection. A successful save SHALL write to the intake only on a match. A process with no intake store SHALL make no intake lookup.

#### Scenario: A kept row without a target key is not superseded

- **WHEN** a kept row's arguments give no target key
- **THEN** only a redeem or a dismissal closes it

#### Scenario: A save on a machine with no intake store makes no lookup

- **WHEN** a CLI save commits on a vault that has no intake store
- **THEN** the save opens no intake database

### Requirement: A kept save keeps its staged files

When a covered save fails after it staged a fetched or held file, the service SHALL keep the file as a pinned hold in its own private store, outside the session's hold quota, binding and sweep. The stored arguments SHALL name it by a `pinned:<id>` handle, which a redeem resolves under the row's scope check without the session binding. The hold SHALL count against the scope's byte cap until a redeem or a dismissal releases it.

#### Scenario: A failed file save pins its staged file

- **WHEN** a covered Evidence save with a fetched file fails after staging the file
- **THEN** the kept row names the file by a pinned handle
- **AND** the hold does not count against the session's hold quota

#### Scenario: A redeem in a later session uses the pinned file

- **WHEN** the session that staged the file has ended
- **AND** the owner's agent redeems the row from a new session
- **THEN** the save commits with the pinned file
- **AND** the pinned hold is released

### Requirement: A busy capture that stored some files redeems only the rest

A busy file capture that answers `committed: null` SHALL keep a row that records each file's state: a stored file with its stored reference, an unstored file with its pinned handle. Its reply SHALL lead with "Partly saved: N of M files are saved. The other files are kept as <ref>." A redeem SHALL send only the unstored files, because a held file that was stored cannot be claimed again.

#### Scenario: A redeem of a partly saved capture stores only the rest

- **WHEN** a capture of three held files stores two and the store is busy for the third
- **THEN** the reply leads with "Partly saved: 2 of 3 files are saved."
- **AND** a redeem of its reference stores only the third file and returns the two stored references

### Requirement: A kept row drops only links whose bytes were never staged

A `kept` or `failed` row SHALL drop a signed download link whose bytes were never staged when its grace ends, and a redeem of that file SHALL ask for the file again. A file whose bytes were staged SHALL stay pinned. An open receipt SHALL keep its links.

#### Scenario: A link not fetched within the grace asks for the file again

- **WHEN** a kept row names a signed link that was not fetched before the grace ended
- **THEN** the row no longer holds the link
- **AND** its redeem asks the agent to attach the file again

#### Scenario: A staged file outlives its link

- **WHEN** a kept row's file was fetched and staged before the save failed
- **THEN** the row keeps the pinned file after the grace ends

### Requirement: Kept inputs are bounded per scope and per cell

Each caller scope (client binding plus login family) SHALL have kept caps of 64 rows and 64 MiB by default, and each cell 256 rows and 256 MiB, all configuration and apart from the open-save caps. Row caps SHALL leave out superseded rows; byte caps SHALL count stored arguments and pinned files, a superseded row's until dismissal. At any cap, or for arguments over 4 MiB, the service SHALL keep nothing new, count the event and reply "Not saved: <reason>. Your input was not kept", naming why.

#### Scenario: A full scope keeps nothing new

- **WHEN** a scope has reached its kept row cap
- **AND** another covered save is refused
- **THEN** the reply says that the input was not kept and names the cap
- **AND** the intake holds no new row

#### Scenario: A full cell keeps nothing new

- **WHEN** the kept rows of all scopes together have reached the cell's row cap
- **AND** a covered save of a scope below its own cap is refused
- **THEN** the reply says that the input was not kept and names the cell cap
- **AND** the intake holds no new row

#### Scenario: Superseded rows leave the row cap but keep their bytes

- **WHEN** a scope holds 64 kept rows and a later save supersedes one of them
- **THEN** the scope can keep one new row
- **AND** the superseded row's bytes still count toward the byte caps until it is dismissed

#### Scenario: A replaced connector's rows stay with the old scope

- **WHEN** a login's connector is replaced by a new client binding
- **THEN** the new scope's notice does not count the old scope's kept rows
- **AND** a redeem from the new scope gets the not-found answer for them

#### Scenario: Kept rows do not block queueing

- **WHEN** a scope has reached its kept caps
- **AND** an eligible busy save arrives
- **THEN** the intake queues it

#### Scenario: An oversized save says it was not kept

- **WHEN** a covered save with more than 4 MiB of arguments is refused
- **THEN** the reply says that the input was not kept because it is too large to keep

### Requirement: Kept, crash and outcome-unknown rows count in the kept caps

Every `kept` row, sweep crash row, outcome-unknown row and `failed` row that a `not_landed` settlement leaves SHALL count in the kept caps while it holds arguments. A queued save that fails in the drainer SHALL keep its arguments outside them. A crash or outcome-unknown row that meets a full cap SHALL still be written, without its arguments, and SHALL say that the input was not kept. Rows that count in the kept caps SHALL charge nothing to the admission totals.

#### Scenario: An outcome-unknown row at a full cap keeps its outcome but not its input

- **WHEN** a scope has reached its kept byte cap
- **AND** a covered save of that scope ends with an unknown outcome
- **THEN** the intake holds an outcome-unknown row for it with no arguments
- **AND** the row says that the input was not kept

#### Scenario: Kept rows leave room for queueing in early receipts mode

- **WHEN** early receipts mode is on and the kept rows fill the cell's byte cap
- **THEN** the admission totals do not include them, and an eligible busy save still queues

### Requirement: The owner hears when kept saves are full

While a caller's scope or its cell is at a kept cap, the caller's `save_notice` SHALL add the line "Kept saves are full; review them to keep new ones.", and SHALL carry that line alone when no save is unresolved. On a personal install, a reply that keeps nothing because of a cap SHALL name the owner review and `evermatter intake list`. A Cloud cap reply SHALL name no local command.

#### Scenario: A full scope shows on every owner reply

- **WHEN** a scope on a personal install has reached its kept byte cap
- **THEN** each owner reply of that scope carries "Kept saves are full; review them to keep new ones."
- **AND** the line goes once the scope is below every cap

#### Scenario: A personal cap reply names where to review

- **WHEN** a personal install refuses a covered save and keeps nothing because a kept cap is full
- **THEN** the reply says that the input was not kept and names the owner review and `evermatter intake list`

### Requirement: Keeping an input fails open within a bound

The kept write SHALL have its own wait bound within the write budget. A write that misses it SHALL reply `kept: unavailable` with "Evermatter could not keep your input this time", and the service SHALL count the miss and alert the operator. Under the measured load, misses SHALL stay under 0.1% of refused covered saves.

#### Scenario: A kept write that misses its bound says so

- **WHEN** the intake cannot take the kept write within its bound
- **THEN** the reply carries `kept: unavailable` and the refusal
- **AND** the service counts the miss

### Requirement: Kept content lasts until the owner dismisses it

A `kept` row, a superseded row and a `failed` row SHALL keep their arguments until they are applied or the owner dismisses them, with no time limit, on Cloud cells as on personal installs. Dismissal SHALL delete the row and release its pinned files. On a Cloud cell, dismissal SHALL wait for the Cloud switch. Owner lists SHALL show `kept` and superseded rows with the failed saves.

#### Scenario: An unanswered kept row stays

- **WHEN** a kept row on a personal install is neither redeemed nor dismissed for a month
- **THEN** it still holds its full arguments

#### Scenario: Owner review lists kept rows

- **WHEN** a scope has a kept row and a superseded row
- **THEN** `evermatter intake list` and the queued-write review list both with their references

#### Scenario: A Cloud row stays while the switch is off

- **WHEN** the Cloud switch is off and a Cloud kept row is neither redeemed nor superseded for a month
- **THEN** it still holds its full arguments and its pinned files

#### Scenario: No kept reply names an end date

- **WHEN** a personal install or a Cloud cell keeps a refused save
- **THEN** the reply names no end date and the row stays until it is applied, superseded or dismissed

### Requirement: Every owner reply carries a count-only save notice

Every reply from the serving process to an owner caller, reads included, SHALL carry a `save_notice` while the caller has unresolved saves or a full kept cap. It SHALL carry counts and the full-cap line only, with no title or reference, and count outcome-unknown saves apart from failed ones. The service SHALL record no delivery. Delegated sessions, stdio, the CLI and a Cloud cell whose switch is off SHALL get none.

#### Scenario: A read carries the notice

- **WHEN** a login's save failed after its call answered "Not confirmed yet"
- **THEN** that login's next `search_memory` reply carries "1 save failed; see review."
- **AND** the notice names no title, reference or argument

#### Scenario: Saves not confirmed are counted apart

- **WHEN** a scope holds two failed rows and one row marked outcome unknown
- **THEN** each owner reply carries "2 saves failed and are kept, 1 save not confirmed; see review."

#### Scenario: A reply that does not arrive loses no notice

- **WHEN** a reply that carries the notice times out before it reaches the caller
- **THEN** the caller's next reply carries the same notice

#### Scenario: Failed rows from an earlier release count

- **WHEN** a scope holds three failed rows written by an earlier release
- **THEN** each owner reply carries "3 saves failed and are kept; see review." until the owner dismisses them

### Requirement: Notice counts stay current without slowing a reply

The serving process SHALL keep the notice counts in memory and apply its own intake transitions to them directly, so its next reply is exact. A change by another process, found through the intake store's `data_version` and change sequence, SHALL start one recount off the reply path, single-flight, on a connection of its own. Replies SHALL never wait for a recount. A failed recount SHALL be retried; the counts SHALL turn unknown only when no recount succeeds within 60 s.

#### Scenario: A failure in the serving process is on the next reply

- **WHEN** the serving process's drainer settles an open receipt as failed after its call answered "Not confirmed yet"
- **THEN** the sending login's next reply carries the notice for it
- **AND** no recount ran for that change

#### Scenario: A change of the serving process starts no recount

- **WHEN** only the serving process changed the intake since the last change check
- **THEN** no recount runs, and the counts already hold the change

#### Scenario: A dismissal from the CLI clears the notice

- **WHEN** a scope's only failed row is dismissed with `evermatter intake dismiss <ref>` while the service runs
- **THEN** once the recount that the change starts has finished, the service's owner replies carry no notice

#### Scenario: A kept row enters the notice when its grace ends

- **WHEN** a refused save's reply named its kept reference
- **AND** its 600 s grace passes with no other intake change
- **THEN** the next owner reply carries "1 save failed; see review."

#### Scenario: A slow recount does not make the counts unknown

- **WHEN** a recount is still running as replies arrive
- **THEN** each of those replies carries the notice from the current counts
- **AND** none says that Evermatter could not check for failed saves

#### Scenario: Concurrent changes start one recount at a time

- **WHEN** another process commits many intake writes while a recount runs
- **THEN** at most one further recount follows the running one

#### Scenario: A failed recount is retried

- **WHEN** a recount fails
- **THEN** the counter retries it after 1 s, then at doubling intervals of at most 30 s
- **AND** replies keep the last known counts until 60 s pass with no successful recount

#### Scenario: A count that could not load is visible

- **WHEN** the load at start failed, or no recount succeeded within 60 s of the first failure
- **THEN** the notice says that Evermatter could not check for failed saves

#### Scenario: The notice adds no query when nothing changed

- **WHEN** no intake row changed since the counts loaded
- **THEN** a read that carries the notice runs no intake query beyond the change check

### Requirement: A Cloud cell keeps inputs while the person's parts wait for the gateway

A Cloud cell SHALL keep refused saves, redeem them through their reference and supersede them, within the scope and cell caps. It SHALL give a busy save the answer budget and the busy refusal. One Cloud switch SHALL hold the notice, the snapshot checks before queueing, and preparing, settling and dismissing, off until the gateway confirmation assertion exists. While off, no Cloud reply SHALL promise settlement in Cloud Home or name a local command.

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

- **WHEN** the Cloud switch is off and a store hold lasts longer than W
- **AND** a Cloud login sends an eligible keyed save
- **THEN** the reply is the busy refusal and the input is kept
- **AND** the reply carries no queued receipt and no notice

#### Scenario: A Cloud read carries no notice

- **WHEN** the Cloud switch is off and a Cloud login has a failed save
- **THEN** its reads carry no `save_notice`

#### Scenario: A Cloud cell refuses a prepare while its switch is off

- **WHEN** the Cloud switch is off and an agent sends `decide_review_item` with `settle` for a Cloud row
- **THEN** the call is refused and the row is unchanged
- **AND** the refusal names no review in Cloud Home and no local command

#### Scenario: An outcome-unknown Cloud row asks for one check

- **WHEN** the Cloud switch is off and a Cloud save ends outcome unknown
- **THEN** the reply tells the agent to check once whether the save is there and to tell the person
- **AND** it says that nothing more is needed from the agent
- **AND** the row stays listed as not confirmed in `unsettled_writes`

#### Scenario: A Cloud edit sent as JSON text with its version binds that version

- **WHEN** the Cloud switch is off and a Cloud login sends `edit_record` with `record` set to the text `{"record_id": ..., "item_version": ...}`
- **AND** no other save changed the row after that version
- **THEN** the edit commits on that version of the row

### Requirement: A busy save is held durably while its call waits for an answer

The serving HTTP process SHALL hold a save durably while the vault mutation boundary stays busy and its call waits, instead of returning `MUTATION_BUSY`. The hold SHALL survive a process kill and a power loss before the call waits on it. An eligible save SHALL wait for the boundary for at most the intake wait (2 s by default) or the time W leaves, whichever is less. The call SHALL answer applied, refused or busy within W, and SHALL NOT report the save as queued or accepted.

#### Scenario: A save during a long hold comes back busy

- **WHEN** a long writer holds the boundary for longer than W
- **AND** the owner sends an `observe_memory` save through MCP
- **THEN** within W plus the kept-write bound the call returns the busy refusal with `committed: false` and no `queued_write.ref`
- **AND** the reply names no page title or id

#### Scenario: A save that lands inside the budget answers with its outcome

- **WHEN** a writer holds the boundary
- **AND** the owner sends an `observe_memory` save that the drainer applies within W of entry
- **THEN** the call returns the save's own success reply

#### Scenario: A save during start-up waits inside its budget

- **WHEN** the serving process has just started, or taken over after an upgrade, and still waits for retrieval to be ready
- **AND** the owner sends an eligible save that meets a busy boundary
- **THEN** the save is held and applied if the boundary frees within W, because the drainer starts before the start-up waits
- **AND** otherwise the call answers busy with its input kept

### Requirement: Queued saves land once, in arrival order, and answer their waiting calls

One drainer in the serving process SHALL apply queued saves in acceptance order, through the ordinary dispatcher, as the principal that sent each save. A contention refusal during application SHALL leave the save queued and retried until the head wait ends it. A new eligible save that arrives while saves are queued SHALL be queued behind them at once, without waiting for the queue to empty. The one exception is a resent give-up with no effect: it SHALL queue at the tail.

#### Scenario: Two clients' saves land after the hold ends

- **WHEN** saves from two clients wait on a hold that ends inside W
- **THEN** every waiting save commits exactly once, in the order it was queued

#### Scenario: An edit sent after a queued create runs after it

- **WHEN** a `remember` save is queued
- **AND** an `edit_memory` of that page arrives while the create is still queued
- **THEN** the edit is applied after the create
- **AND** if the create gives up at the end of the head wait, the edit runs next and fails with its ordinary missing-page refusal, which is not queued again

#### Scenario: A save whose prepared basis moved is retried

- **WHEN** another write or a native edit changes a Records collection after a queued save prepared against it and before it commits
- **THEN** the replay refuses with `COLLECTION_STORE_BASIS_MOVED` and `committed: false`, a contention refusal
- **AND** the save stays queued and applies on a later attempt

#### Scenario: A save whose request or store changed stays final

- **WHEN** a queued save's replay finds that its request or the store instance it read changed
- **THEN** the replay refuses with `COLLECTION_STORE_INPUT_CHANGED`
- **AND** the save settles failed instead of being retried

#### Scenario: A save behind queued saves queues at once

- **WHEN** saves are queued and not yet applied
- **AND** the owner sends another eligible save
- **THEN** the save is queued behind them without waiting the intake wait
- **AND** the call replies with its outcome within W of entry, or with the busy refusal
- **AND** a save that commits inside W is applied after the earlier ones

## RENAMED Requirements

- FROM: `### Requirement: The declared value refusal holds nothing and names the resend`
- TO: `### Requirement: The declared value refusal keeps the save and names the redeem`

## MODIFIED Requirements

### Requirement: An accepted save has a durable receipt before dispatch

The service SHALL persist a covered save and its resume inputs before it runs or is reported accepted. Outside explicit heavy work the call SHALL answer within the answer budget; explicit heavy work SHALL return one pollable reference. A Source batch file SHALL stay outside acceptance until the service can retain and resume it. Refusals that need only the request or its authorisation SHALL be immediate; others that read vault state SHALL come from the replay, except the declared value refusal.

#### Scenario: The store cannot take the write

- **WHEN** the collection store is occupied and a covered save passes admission
- **THEN** the service persists the save, and the call answers within the answer budget: applied, refused or busy
- **AND** explicit heavy work returns its accepted reference without waiting for the store, and checking it reports the accepted state without claiming a canonical write

#### Scenario: A write needs an original that the service cannot retain

- **WHEN** a save has no file that the service can retain and resume
- **THEN** the service gives the specific input refusal and issues no receipt

#### Scenario: The service can keep only part of an attached Source batch

- **WHEN** some attachments cannot be acquired and other attachments have durable custody
- **THEN** the receipt covers the files in durable custody
- **AND** the receipt keeps the other files' specific acquisition refusals

#### Scenario: A save its arguments condemn is not accepted

- **WHEN** a covered save carries an input that a check of the request alone refuses, such as a Source `custody_only` value that is not a boolean
- **THEN** the service returns that refusal at once, with the same code and remediation that commit would give
- **AND** it issues no receipt

#### Scenario: A refusal that reads vault state comes from the replay

- **WHEN** a covered Source save names a sensitivity class that the vault declares only after the save is persisted
- **THEN** the service holds the save without reading the vault's classes
- **AND** the replay applies the save with that class
- **AND** a class that the vault still does not declare at the replay refuses the save with the command's own refusal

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

### Requirement: A resend of a queued save runs nothing

While a save is queued or being applied, a resend with the same identity and payload SHALL wait on that save within the answer budget, and return its outcome or the busy refusal without running. For a retained failure within the original retry window, this also applies when the store or loaded index can identify it. The same identity with a different payload SHALL be a different save.

#### Scenario: A resend while queued runs nothing

- **WHEN** a save is queued
- **AND** the caller resends the same call with the same idempotency identity
- **THEN** the call waits on the same save and replies with its outcome, or with the busy refusal when W ends first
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

### Requirement: An acknowledgement-pending covered save names its receipt

In the serving process, a covered save that meets `MUTATION_ACKNOWLEDGEMENT_PENDING` or `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN` SHALL get an open receipt that settles through the earlier claim, written before the reply. Inside the ceiling the reply SHALL be its outcome; past the ceiling it SHALL lead with "Not confirmed yet" and give the reference. Stdio, the CLI, REST calls without an idempotency key, Cloud cells and delegated sessions SHALL keep the bare refusal.

#### Scenario: An identical covered save is still executing

- **WHEN** a covered save arrives while an earlier claim on the same identity is still executing
- **AND** the service would refuse it as `MUTATION_ACKNOWLEDGEMENT_PENDING`
- **THEN** the reply is the earlier claim's outcome when it settles within the ceiling C of entry
- **AND** otherwise the reply leads with "Not confirmed yet" and carries a `queued_write.ref`
- **AND** checking that reference reports the outcome once it settles, and the write runs again only when the earlier claim did not commit
- **AND** the receipt of a fetched Source keeps none of the caller's signed download links

#### Scenario: A committed save with an uncertain acknowledgement resolves inside the ceiling

- **WHEN** a covered save meets `MUTATION_COMMITTED_ACKNOWLEDGEMENT_UNCERTAIN`
- **AND** the commit's acknowledgement settles within the ceiling C of entry
- **THEN** the reply is the save's own success reply

### Requirement: Unsettled saves stay on every reply until their state settles

Every recall reply, and every reply to a save the intake admits, to an owner caller with unsettled saves SHALL carry an `unsettled_writes` block, read within 100 ms. It SHALL list the caller's open receipts, queued saves that no call waits on, failed saves and `kept` rows past their grace, each with its reference and title or tool, led by one sentence the agent can repeat to the user. A save SHALL leave it only when applied, superseded, settled or dismissed. The service SHALL record no delivery.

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

- **WHEN** a login's save is still open after its reply said "Not confirmed yet"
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

Each `unsettled_writes` entry SHALL say how it clears. A `kept` row, or a `failed` one with `committed: false`, SHALL name its `review.redeem_save` call, leaving a key-only edit's `record` or `plan_item` override to fill, or with no arguments ask for one resend. An outcome-unknown row SHALL ask for a landing check, then the settlement. A personal install SHALL name `evermatter intake dismiss <ref>`. A Cloud cell SHALL name no local command and, while its switch is off, ask for the check alone.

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

#### Scenario: A row with an unknown outcome names the owner's settlement

- **WHEN** a login's save is marked outcome unknown
- **THEN** that login's replies tell the agent to check whether it landed and to prepare the owner's settlement
- **AND** they name no `review.redeem_save` call for it

#### Scenario: A Cloud login is sent to redeem, not to a local command

- **WHEN** the Cloud switch is off and a Cloud login has a kept save
- **THEN** its replies name the `review.redeem_save` call for it
- **AND** they name no local command and no review in Cloud Home

#### Scenario: A Cloud row with an unknown outcome asks nothing more after the check

- **WHEN** the Cloud switch is off and a Cloud login's save is marked outcome unknown
- **THEN** its replies list the save as not confirmed and ask the agent to check once whether it landed
- **AND** they say that nothing more is needed from the agent, and name no settlement

### Requirement: Callers can read a queued save's outcome

`review_memory(mode="queued-write")` SHALL list open saves in arrival order, then failed, kept and superseded saves newest first, bounded by `limit`. With `ref` it SHALL return the save's state (`queued`, `applying`, `applied`, `failed`, `kept` or `redeeming`, and whether superseded), its attempts, its outcome when applied, its refusal, and its arguments until applied. `coordination_status` SHALL report the queued, applying, failed and kept counts and the oldest queued save's age, or `unknown`.

#### Scenario: A later session checks a queued save

- **WHEN** a save was queued in one session
- **AND** a later session reads its `ref` after the save landed
- **THEN** the read reports `applied` with the compact outcome of the commit

#### Scenario: A link value that names no page yet comes first

- **WHEN** a queued Records save is applied
- **AND** its commit warns that a link value names no page the caller can read, so the value was stored as written
- **THEN** the read of its `ref` leads with "Saved. <field> names no page yet, so reads will not show it until that page exists."

#### Scenario: A kept save reads as kept

- **WHEN** a refused save was kept
- **THEN** the read of its `ref` reports `kept` with its refusal, its full arguments and its `review.redeem_save` call

#### Scenario: A superseded save says so

- **WHEN** a later save to the same target superseded a kept row
- **THEN** the read of its `ref` reports `kept`, superseded, with its arguments

#### Scenario: An unreadable store is not reported as empty

- **WHEN** the intake store cannot be read
- **THEN** `coordination_status` reports the intake as `unknown`, not as zero saves

### Requirement: A save its arguments condemn is refused, not queued

Before accepting a save, the serving process SHALL apply its argument checks: compact observation metadata, an episode recap's own validation, and the argument rules of `record_memory` and `plan_memory`. A save that one of them refuses SHALL get that refusal at once and be kept, not queued, even when the egress filter faults. Refusals that read vault state SHALL stay at the replay, except the declared value checks, on every cell, and the snapshot checks, on a Cloud cell once its switch is on.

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

### Requirement: A Records value its declared fields refuse is refused before queueing

Before queueing a `record_memory` append or update, the service SHALL check values against declared types, formats, enums and nested field rules. It SHALL refuse at once only if the route is open and the writer would refuse that value first; others SHALL queue. A guarded edit SHALL queue if any save is open at the mark or enters the intake during the check. Unknown and required fields and the named row SHALL follow the snapshot checks and their Cloud exception. Each refusal SHALL keep the save.

#### Scenario: An undeclared Records value behind the queue is refused at once

- **WHEN** an owner sends a `record_memory` append whose value lies outside a field's declared enum
- **AND** the normal route is open and the writer would refuse that value first
- **AND** earlier saves are still queued
- **AND** there is no open queued save of a command that declares `sets_any_frontmatter_field`, and no open `record_memory` or `plan_memory` save carrying `manifest_text`
- **THEN** the call returns `SCHEMA_ENUM` with a kept reference
- **AND** the intake queues only the earlier saves and keeps the refused call as a `kept` row

#### Scenario: A stale Records edit keeps its guard refusal

- **WHEN** an owner sends a busy `record_memory` update with an undeclared value and a stale row or container guard
- **THEN** the update is queued
- **AND** the replay returns the same stale guard refusal as a direct update

#### Scenario: An earlier save can change the guards of a Records edit

- **WHEN** an owner sends a busy `record_memory` update with an undeclared value and current guards
- **AND** another save is open at the queue mark or enters the intake during the value check
- **THEN** the update queues and the writer checks its guards after the earlier save

### Requirement: A Planning value that the vault does not define is refused before queueing

For store-owned Planning saves, the intake SHALL check supplied values, including an add's explicit null, against Planning and field rules. It SHALL give a value refusal only if the normal route is open, this is the writer's first refusal, and any required store read below succeeds. Otherwise it SHALL queue.

#### Scenario: A Planning status outside the Planning values behind the queue is refused at once

- **WHEN** an owner sends a `plan_memory` add whose `status` is null or not one of the vault's Planning statuses
- **AND** the collection is store-owned and its save route is open
- **AND** earlier saves are still queued
- **AND** there is no open queued save of a command that declares `sets_any_frontmatter_field`, and no open `record_memory` or `plan_memory` save carrying `manifest_text`
- **THEN** the call returns `INVALID_PLAN` with the statuses that the vault defines and a kept reference
- **AND** the intake queues only the earlier saves and keeps the refused call as a `kept` row

#### Scenario: The busy check honours a disabled summary route

- **WHEN** an owner sends a `plan_memory` add with an undeclared enum value to a store-owned summary collection
- **AND** the summary release gate is off and the store is busy
- **THEN** the save queues for the route's own refusal at replay without disclosing the collection's enum values

#### Scenario: A read-only Cloud cell refuses a save with a backlog

- **WHEN** a Cloud cell is in read-only mode, the store is busy and an earlier save is queued
- **AND** an owner sends a Planning save with an undeclared value
- **THEN** the ordinary dispatcher refuses the write with `CLOUD_CELL_READ_ONLY`
- **AND** the intake holds only the earlier save and discloses no allowed values

#### Scenario: A busy add to a file collection is queued

- **WHEN** an owner sends a `plan_memory` add with an undeclared enum value to a file-backed collection
- **AND** earlier saves are still queued
- **THEN** the save is queued
- **AND** its replay gives the same refusal as a direct add

### Requirement: The declared value refusal keeps the save and names the redeem

A declared Records refusal SHALL carry the refusal code, the field, the allowed values in its message and the per-field issues. A declared Planning refusal SHALL carry its commit rule's code and message for that value. Each SHALL hold no candidate and keep the save as a `kept` row, on a Cloud cell too. Its remediation SHALL name the `review.redeem_save` call with a corrected value, or at a cap a resend with one. It SHALL leave through the same terminal egress filter as a direct refusal.

#### Scenario: A busy refusal leaves through the egress filter as a direct one does

- **WHEN** a collection's declared values include a credential
- **AND** an owner sends an `add_record` with an undeclared value, once directly and once behind the queue
- **THEN** both calls return `SCHEMA_ENUM` with the credential blocked
- **AND** the busy refusal says that its input is kept and names the `review.redeem_save` call

#### Scenario: A Cloud declared value refusal names the redeem

- **WHEN** the Cloud switch is off and the store is busy
- **AND** a Cloud login sends an `add_record` with an undeclared value
- **THEN** the refusal says that its input is kept and names the `review.redeem_save` call with a corrected value
- **AND** it names no local command

## REMOVED Requirements

### Requirement: A busy save is accepted durably instead of refused

**Reason**: A busy save is no longer accepted with a receipt to poll. Its call answers applied, refused or busy within the answer budget, and a busy answer keeps the input as a refused row. "A busy save is held durably while its call waits for an answer" and "A busy answer is a refusal that keeps the input" replace it.

**Migration**: Read the busy refusal's `retry_after_ms` and send the same call again. An identical resend that commits settles the kept row.

### Requirement: Queued saves land once, in arrival order

**Reason**: A save behind queued saves no longer returns a queued receipt, and its call answers within the answer budget. "Queued saves land once, in arrival order, and answer their waiting calls" replaces it with the same rules for the drainer.

**Migration**: Read the call's own reply, applied or busy, instead of a queued receipt.
