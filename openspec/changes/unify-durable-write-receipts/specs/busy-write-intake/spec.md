## ADDED Requirements

### Requirement: An accepted save has a durable receipt before dispatch

The service SHALL persist a covered save and all inputs needed to resume it before a worker can take it or a response reports it accepted. It SHALL return one pollable reference for that save. A file in a Source batch SHALL stay outside acceptance until the service can retain and resume it. Refusals that need only the request or its authorisation SHALL remain immediate. Other refusals that read vault state SHALL come from the replay, except the declared value refusal this capability defines.

#### Scenario: The store cannot take the write

- **WHEN** the collection store is occupied and a covered save passes admission
- **THEN** the service returns its accepted reference without waiting for the store to take it
- **AND** checking the reference reports the accepted state without claiming a canonical write

#### Scenario: A write needs an original that the service cannot retain

- **WHEN** a save has no file that the service can retain and resume
- **THEN** the service gives the specific input refusal and issues no receipt

#### Scenario: The service can keep only part of an attached Source batch

- **WHEN** some attachments cannot be acquired and other attachments have durable custody
- **THEN** the receipt covers the files in durable custody
- **AND** the receipt keeps the other files' specific acquisition refusals
- **AND** once the drainer applies the batch, the receipt settles failed with `SAVE_INCOMPLETE`, names each file that it could not fetch in its file outcomes and in `unapplied`, and stays in `unsettled_writes` until the owner dismisses it

#### Scenario: A save its arguments condemn is not accepted

- **WHEN** a covered save carries an input that a check of the request alone refuses, such as a Source `custody_only` value that is not a boolean
- **THEN** the service returns that refusal at once, with the same code and remediation that commit would give
- **AND** it issues no receipt

#### Scenario: A refusal that reads vault state comes from the replay

- **WHEN** a covered Source save names a sensitivity class that the vault declares only after the save is accepted
- **THEN** the service accepts the save and returns its reference without reading the vault's classes
- **AND** the replay applies the save with that class
- **AND** a class that the vault still does not declare at the replay settles the receipt as failed with the command's own refusal

### Requirement: The same receipt resolves to one terminal outcome

The service SHALL settle each accepted reference as committed or failed with a reason. It SHALL treat unsettled commit evidence as unknown and never replay it automatically. A matching resend within the retry window SHALL return the same reference, including when it failed. The service SHALL verify current authority at receipt lookup and before application. A save whose reply names rows or files that it did not apply SHALL settle failed with its arguments kept, never applied.

#### Scenario: The serving process exits before it responds

- **WHEN** the service has persisted an accepted save and exits before it responds
- **THEN** after restart a matching resend returns the same reference
- **AND** the server applies the save once or settles it with a failure reason

#### Scenario: The server cannot determine whether a write committed

- **WHEN** the service recovers a write whose canonical effect cannot be proved or ruled out
- **THEN** its reference reports a failed settlement with an unknown commit outcome
- **AND** a matching resend returns the same reference without executing another write
- **AND** no reply claims that the unresolved save wrote nothing

#### Scenario: A caller guesses another caller's receipt

- **WHEN** a different account requests an accepted reference
- **THEN** the lookup yields the same response as a missing reference
- **AND** the receipt is absent from that caller's lists and `unsettled_writes`

#### Scenario: A caller resends a write after an upgrade

- **WHEN** a matching save already has an outcome or an active claim under the previous version
- **THEN** the new version returns that outcome or claim state without accepting the same save again

#### Scenario: A save that applies only part of its content settles failed

- **WHEN** a queued `bulk_upsert` skips a rejected row under `on_reject: "skip"`, or stops at one under the default `abort`, or a queued file batch stores some files and fails others for a reason other than a busy boundary
- **THEN** its reply carries `unapplied` with the count and request positions of each row or file it did not apply, and the inline reply carries the same key
- **AND** the receipt settles failed with `SAVE_INCOMPLETE`, says whether the rest was saved, and keeps the save's arguments
- **AND** the failure keeps `unapplied` when the rest of the reply exceeds the receipt's outcome budget
- **AND** a kept file that a busy boundary refused leaves the receipt open while the drainer retries that file

#### Scenario: An earlier dispatcher can still execute the original write

- **WHEN** an ingress cannot prove that the earlier dispatcher has relinquished the original identity
- **THEN** the ingress does not use pre-dispatch acceptance for that identity
- **AND** rollback to inline execution still returns any existing intake receipt for a matching resend

### Requirement: An acknowledgement-pending covered save names its receipt

A covered save that meets `MUTATION_ACKNOWLEDGEMENT_PENDING` SHALL get, in place of that bare refusal, the receipt of a save that settles through the earlier claim: commit unconfirmed, with its `queued_write.ref`. This change leaves that refusal unchanged, without a reference, on stdio, the CLI, REST calls without an idempotency key, Cloud cells and delegated sessions, and when a check refuses after the write returned.

#### Scenario: An identical covered save is still executing

- **WHEN** a covered save arrives while an earlier claim on the same identity is still executing
- **AND** the service would refuse it as `MUTATION_ACKNOWLEDGEMENT_PENDING`
- **THEN** the reply is a receipt whose commit is unconfirmed, with a `queued_write.ref`
- **AND** checking that reference reports the outcome of the earlier claim once it settles, without running the write again
- **AND** the receipt of a fetched Source keeps none of the caller's signed download links

### Requirement: An accepted Source batch retries its busy files on its receipt

When the drainer applies an accepted `save_source` batch with kept originals, and the vault boundary refuses some files after others are stored, the receipt SHALL keep each file's outcome and SHALL stay open while the drainer applies the refused files from their kept originals. The retry SHALL NOT store a file that an earlier attempt of the receipt stored. The head wait SHALL end the retries, and it SHALL run once across the batch's attempts rather than restart with each one.

#### Scenario: A partly stored batch keeps its per-file outcome

- **WHEN** the drainer stores three files of an accepted eight-file batch and the boundary refuses the other five
- **THEN** checking the reference reports the receipt as accepted, with each file's outcome and the stored files' references
- **AND** it still reports the same outcomes after the implicit-key replay record has expired
- **AND** the kept originals of the five refused files still count against the admission byte cap

#### Scenario: The busy files land once the boundary frees

- **WHEN** the boundary frees while such a receipt is open
- **THEN** the drainer stores the five refused files from their kept originals, without the caller or its download URLs
- **AND** the receipt settles as committed with all eight files stored, and the vault holds one Source for each file

### Requirement: A partly stored Source batch names each file when it fails

When the receipt of a partly stored accepted Source batch settles failed, it SHALL settle with `SAVE_INCOMPLETE` and `committed: true`. The failure SHALL carry each file's outcome, `unapplied` for the files that no attempt stored, and `unconfirmed` for the files that the last attempt may have stored. When the batch ends after a refusal, `cause` SHALL carry that refusal's code. A resend SHALL follow the resend rule and store only the files not yet stored.

#### Scenario: The head wait ends a batch that stays busy

- **WHEN** the boundary still refuses the remaining files after the head wait
- **THEN** the receipt settles failed with `SAVE_INCOMPLETE`, `cause` `MUTATION_BUSY`, each file's outcome and `unapplied` for the files not stored, and reports that the stored files committed
- **AND** it never settles as a busy refusal that reports a commit
- **AND** each file that no attempt stored reads as not stored
- **AND** dismissing the receipt releases its kept originals without an effect check

#### Scenario: A resend after the head wait retries only the files not stored

- **WHEN** the caller sends the same save again after such a receipt failed at the end of the head wait
- **THEN** the reply is the same receipt, accepted again behind the saves accepted before the resend
- **AND** the drainer stores only the files not yet stored, from their kept originals, and the vault holds one Source for each file

#### Scenario: A retry that writes nothing keeps the stored files' outcomes

- **WHEN** a later attempt of such a receipt fails before it writes anything, for example because the login that sent it has ended
- **THEN** the receipt settles failed with `SAVE_INCOMPLETE`, that attempt's code in `cause` and each file's outcome, and reports that the stored files committed

#### Scenario: A retry whose commit is unconfirmed still names the stored files

- **WHEN** a later attempt of such a receipt crashes after it reaches its commit
- **THEN** the receipt settles failed with `SAVE_INCOMPLETE` and `cause` `MUTATION_OUTCOME_UNKNOWN`
- **AND** it names the files that earlier attempts stored, and reports as unconfirmed every file that the crashed attempt sent again: each kept file that no earlier attempt stored, refused as busy or not
- **AND** those files are named in `unconfirmed`, and `unapplied` names only a file that no attempt sent, such as one that could not be fetched at acceptance
- **AND** dismissing the receipt still needs an effect check
- **AND** a login whose access policy withholds stored details reads the failure as `SAVE_INCOMPLETE` with its `cause`

#### Scenario: A retry that fails before its commit gate names the rest as not stored

- **WHEN** a later attempt of such a receipt fails before its commit gate with a refusal that does not say whether it committed
- **THEN** the receipt settles failed with `SAVE_INCOMPLETE`, that refusal's code in `cause`, and each file that no attempt stored named as not stored in `unapplied`
- **AND** dismissing the receipt needs no effect check

### Requirement: Admission remains bounded under backlog

The service SHALL bound accepted work by its configured open-save count and retained bytes. Attachment preparations SHALL reserve capacity before writing bytes and transfer it to the receipt at acceptance. A save beyond either bound SHALL receive a retryable refusal before acceptance. Existing receipts keep their order and report the reason while a temporary dependency keeps them waiting.

#### Scenario: The queue is full

- **WHEN** the per-vault count or byte bound prevents admission
- **THEN** the caller receives the retryable refusal and no accepted reference
- **AND** the service can still settle receipts already in the queue

### Requirement: A failed save's kept originals count against the byte bound

The kept originals of a failed save SHALL count against the admission byte bound until the owner dismisses the save. Until then, a re-send of the same Source returns that failed receipt, unless the resend rule queues the save again; that re-send keeps the kept originals for its attempt.

#### Scenario: A failed save's kept files count until it is dismissed

- **WHEN** a failed save keeps original files
- **AND** a new save would take the retained bytes past the byte bound
- **THEN** the new save receives the retryable refusal
- **AND** after the owner dismisses the failed save, the service releases its kept files and the same new save is accepted

### Requirement: The save at the head of the queue gives up after a set wait

When retryable refusals have held the save at the head of the queue for longer than the head wait, the service SHALL end that save as failed once no attempt is running, and move on to the save behind it. `EXOMEM_WRITE_INTAKE_HEAD_WAIT_SECONDS` sets the head wait; the default is 1800 seconds. The failed save SHALL keep its original input, so it can be re-sent.

#### Scenario: A dependency stays down longer than the head wait

- **WHEN** every attempt of the save at the head of the queue meets a retryable refusal for longer than the head wait
- **THEN** after its last attempt ends, the save settles failed with that refusal, or, when it is a batch that stored some files, with `SAVE_INCOMPLETE` and that refusal's code in `cause`
- **AND** its commit reads not committed when no attempt reached the commit, and unknown when one did
- **AND** the save behind it is attempted and applied
- **AND** the failed save keeps its arguments and original files until the owner dismisses it

#### Scenario: The head wait is not configured

- **WHEN** `EXOMEM_WRITE_INTAKE_HEAD_WAIT_SECONDS` is unset or is not a positive number
- **THEN** the head wait is 30 minutes

### Requirement: The head wait counts only service run time

The head wait SHALL count only time the service ran with the save at the head, on a clock that stops while the machine sleeps. It SHALL count from the first retryable refusal that the running service saw, so a restart counts the wait again and time while the service was stopped or the machine slept never counts.

#### Scenario: A restart starts the head wait again

- **WHEN** the save at the head of the queue met a retryable refusal before the service stopped
- **AND** the service starts again after longer than the head wait
- **THEN** the save's next retryable refusal queues it again and does not end it as failed

#### Scenario: A machine sleep does not count

- **WHEN** the machine sleeps for longer than the head wait while the save at the head of the queue is held
- **THEN** the save's next retryable refusal after the wake queues it again and does not end it as failed

### Requirement: A resend of a save that gave up with its effect proved queues it again

The resend rule: a matching resend SHALL queue a failed save again only when the save gave up at the end of the head wait with its effect proved: no attempt reached its commit, or the last attempt of a partly stored batch proved each file's outcome. It SHALL queue the save under the same reference at the tail of the queue, until the owner dismisses it. A resend of any other failed save SHALL return its failed receipt and run no write.

#### Scenario: A resend after a give-up queues the same save again

- **WHEN** a save gave up at the head of the queue and no attempt reached its commit
- **AND** the caller sends the same save again, even after its retry window has passed
- **THEN** the resend returns the same reference as queued
- **AND** the save is applied once the dependency is available again
- **AND** a resend of a gave-up save whose commit is unknown returns its failed receipt and runs no write
- **AND** a resend of a save that failed for any other reason returns its failed receipt and runs no write

#### Scenario: A resent give-up queues behind later saves

- **WHEN** a save gave up at the head of the queue with no attempt reaching its commit
- **AND** another save was accepted after the give-up and is still queued
- **AND** the caller sends the gave-up save again
- **THEN** the save behind which it queues is applied first, and the resent save after it

### Requirement: Unsettled saves stay on every reply until their state settles

Every recall reply, and every reply to a save the intake admits, to an owner caller with unsettled saves SHALL carry an `unsettled_writes` block, read within 100 ms. The block SHALL list the caller's queued saves that waited past the intake wait and its undismissed failed saves, each with its reference and its title or sending tool, led by one sentence the agent can repeat to the user. A save SHALL leave the block only when applied, or failed and dismissed. The service SHALL record no delivery.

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

#### Scenario: Many unsettled saves stay bounded

- **WHEN** a login has more unsettled saves than the block lists
- **THEN** the block lists the bounded number and gives the totals of queued and failed saves

#### Scenario: An unreadable intake is not reported as settled

- **WHEN** the intake store cannot be read within 100 ms during a recall or a save, or the issuer cannot confirm the login of a caller with unsettled saves
- **THEN** the reply marks `unsettled_writes` unknown instead of omitting it
- **AND** it names no save

#### Scenario: Replays and delegated sessions do not see the block

- **WHEN** the drainer replays a queued save, or a delegated session of the owner recalls or saves
- **THEN** that reply carries no `unsettled_writes` block and changes nothing that a later reply shows

### Requirement: The unsettled block names how to clear a failed save

When the caller has failed saves, the `unsettled_writes` block SHALL name how to clear one: the owner runs `evermatter intake dismiss <ref>` on the machine that hosts the vault. It SHALL say that a failed save can be cleared only there.

#### Scenario: A login with a failed save learns how it is cleared

- **WHEN** a login's queued edit has failed
- **THEN** that login's replies name `evermatter intake dismiss <ref>` on the machine that hosts the vault as the way to clear it

### Requirement: Other owner logins see only a count of failed saves

The `unsettled_writes.diagnostics` of every verified owner login SHALL give the number of undismissed failed saves that the owner's other logins sent, and name the local `evermatter intake list` as the next step. A kept save of another login SHALL count as failed once its grace ends. The block SHALL carry no title, argument, reference or time of those saves, and `user_summary` SHALL NOT mention them. The notice of `name-every-failed-save` names them to a later sign-in of the same client.

#### Scenario: Another login of the owner sees only a count

- **WHEN** a save that one owner client sent fails
- **AND** a second owner client recalls or saves
- **THEN** the second client's `unsettled_writes.diagnostics` counts one failed save of another login and names `evermatter intake list`
- **AND** its `user_summary` says nothing of that save
- **AND** the reply carries no title, argument, reference or time of that save

#### Scenario: Another login's kept save past its grace counts

- **WHEN** the grace of a save that the intake kept for one owner client ends and the save is still open
- **AND** a second owner client recalls or saves
- **THEN** the second client's `unsettled_writes.diagnostics` counts that save with the failed saves of other logins

### Requirement: The other-login count relies on owner-only admission

The service SHALL read the other-login count across the whole vault only while the intake accepts saves from the owner alone (see "Only eligible saves are accepted"). That eligibility is what keeps the count from disclosing another account's activity. A change that admits saves from another account SHALL scope this count to the owner first.

#### Scenario: Only the owner's saves are counted

- **WHEN** a login of the owner reads the count of failed saves from other logins
- **THEN** every save in that count was sent by a login of the owner account

### Requirement: A login's older failed saves count as its own once matched

A failed save under an older access identifier SHALL count as the caller's own once the issuer has matched that identifier to the caller's login. Until then it SHALL count apart as unmatched, as neither the caller's own nor another login's, with `evermatter intake list` as the next step.

#### Scenario: A token refresh leaves a failed save under the older access identifier

- **WHEN** a login's save failed under its access identifier before a token refresh
- **AND** the issuer has matched that identifier to the login
- **THEN** the login's `unsettled_writes` block counts the save among its own failed saves and marks its coverage partial
- **AND** the block does not count the save as another login's

### Requirement: Owner lists show the newest failures first

`review_memory(mode="queued-write")` and the local `evermatter intake list` SHALL list open saves in arrival order, then failed saves with the most recently accepted first. Each open save SHALL keep its queue position, counted in arrival order whatever the display order. A list cut at its limit SHALL keep its counts, set `truncated`, and return a `continuation` that reads the next page without repeating a save.

#### Scenario: More failed saves wait than one page holds

- **WHEN** more failed saves wait than the list limit
- **THEN** the first page lists the open saves with their queue positions and then the most recently accepted failed saves
- **AND** the page gives the total and a `continuation`
- **AND** the call with that `continuation` lists the older failed saves without repeating a save

## MODIFIED Requirements

### Requirement: Queued saves land once, in arrival order

One drainer in the serving process SHALL apply queued saves in acceptance order, through the ordinary dispatcher, as the principal that sent each save. A contention refusal during application SHALL leave the save queued and retried until the head wait ends it. A new eligible save that arrives while saves are queued SHALL be queued behind them at once, without waiting for the queue to empty. The one exception is a save that the resend rule queues again: it SHALL queue at the tail.

#### Scenario: Two clients' saves land after the hold ends

- **WHEN** saves from two clients come back queued during a long hold
- **AND** the hold ends
- **THEN** every queued save commits exactly once, in the order it was accepted

#### Scenario: An edit sent after a queued create runs after it

- **WHEN** a `remember` save is queued
- **AND** an `edit_memory` of that page arrives while the create is still queued
- **THEN** the edit is applied after the create
- **AND** if the create gives up at the end of the head wait, the edit runs next and fails with its ordinary missing-page refusal, which is not queued again

#### Scenario: A save whose prepared basis moved is retried

- **WHEN** another write or a native edit changes a Records collection's rows or manifest, or the row's own pages or cited Sources, after a queued save prepared against it and before it commits
- **AND** the save is an append, a save that pins no guard, or an edit by `item_id`, which reads its guards again on each attempt
- **THEN** the replay refuses with `COLLECTION_STORE_BASIS_MOVED` and `committed: false`, a contention refusal
- **AND** the save stays queued and applies on a later attempt

#### Scenario: A save whose pinned guard moved keeps its stale refusal

- **WHEN** another write moves the `expected_container_hash` or `expected_item_version` that a Records save's caller pinned, after the save prepared and before it commits
- **THEN** the save refuses with `STALE_RECORD`, the refusal that its replay would give
- **AND** an inline save returns that refusal at once instead of a queued receipt, and a queued save settles failed

#### Scenario: A change to the collection's own pages does not refuse a save

- **WHEN** another row's commit writes the collection's summary, log or history pages again while a Records save reads its Sources
- **THEN** the save commits, publishing against its final observation of those pages

#### Scenario: A save whose request or store changed stays final

- **WHEN** a queued save's replay finds that its request or the store instance it read changed
- **THEN** the replay refuses with `COLLECTION_STORE_INPUT_CHANGED`
- **AND** the save settles failed instead of being retried

#### Scenario: A save behind queued saves gets its receipt at once

- **WHEN** saves are queued and not yet applied
- **AND** the owner sends another eligible save
- **THEN** the call returns its queued receipt without waiting the intake wait
- **AND** the save is applied after the earlier ones

### Requirement: Only eligible saves are accepted

A save SHALL be accepted only when the intake is enabled, its drainer runs in the same process, the registry marks the command and operation as queueable, the caller is the owner without a delegated session, the request has a key, and its arguments fit within 4 MiB. The contention path requires `MUTATION_BUSY`, `MUTATION_WARMING`, `COLLECTION_STORE_BUSY` or `COLLECTION_STORE_BASIS_MOVED` with `committed: false`. Ineligible saves SHALL keep the existing `MUTATION_BUSY` contract.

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

### Requirement: The intake stays off the uncontended path

On the contention path, uncontended saves SHALL skip intake storage except for retries, notices and legacy indexes. If the service cannot check for an earlier claim, it SHALL allow retry and report an unknown commit outcome. Pre-dispatch admission SHALL record a receipt before dispatch.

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

### Requirement: Callers can read a queued save's outcome

`review_memory(mode="queued-write")` SHALL list open saves in arrival order, then failed saves newest first, bounded by `limit`. With `ref` it SHALL return that save's state (`queued`, `applying`, `applied` or `failed`), its attempts, its compact outcome when applied, its refusal when failed, and its arguments while queued or failed. `coordination_status` SHALL report the queued, applying and failed counts and the age of the oldest queued save, or `unknown` when the store cannot be read.

#### Scenario: A later session checks a queued save

- **WHEN** a save was queued in one session
- **AND** a later session reads its `ref` after the save landed
- **THEN** the read reports `applied` with the compact outcome of the commit

#### Scenario: A link value that names no page yet comes first

- **WHEN** a queued Records save is applied
- **AND** its commit warns that a link value names no page the caller can read, so the value was stored as written
- **THEN** its outcome lists the field of each such value in `links_without_page`
- **AND** the read of its `ref` leads with "Saved. <field> names no page yet, so it is stored as text and links once a page with that name exists.", naming the first field in that list

#### Scenario: An unreadable store is not reported as empty

- **WHEN** the intake store cannot be read
- **THEN** `coordination_status` reports the intake as `unknown`, not as zero saves

### Requirement: The originating login owns connector receipt disclosure

A signed personal receipt SHALL be available only to its originating owner account, client, and login, or to local administrative recovery. The issuer SHALL verify the login before connector release, except for a new save's own reference in the reply that accepts it. Lookup SHALL give identical results for missing and out-of-scope receipts. Lists, counts, and `unsettled_writes` SHALL apply the same authority, except that every verified owner login receives the count of failed saves that other logins sent, with no detail of those saves.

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
- **THEN** the service preserves the earlier save's eligible execution claim
- **AND** the retry's own answer does not disclose the earlier login's reference, arguments, or outcome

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
- **AND** a resend using the same original identity runs no new write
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

## REMOVED Requirements

### Requirement: The next save names failed queued saves

**Reason**: A notice named once was lost with a reply that never arrived, and it reached only the login whose save carried it. "Unsettled saves stay on every reply until their state settles" and "Other owner logins see only a count of failed saves" replace it.

**Migration**: Read `unsettled_writes` instead of `queued_writes_failed`. A save leaves the block when it is applied, or when it failed and the owner dismisses it.
