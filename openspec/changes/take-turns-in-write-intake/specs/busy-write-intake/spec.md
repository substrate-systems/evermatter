## ADDED Requirements

### Requirement: Logins take turns in the write intake

A login is a save's recorded receipt scope. Its oldest open save is due once back-off ends and no rule holds it. With the receipt-scope index ready, the drainer SHALL apply at most one save per other login before a due save. The index entries read per claim SHALL grow only with the number of logins with open saves. Until the index is ready, the drainer SHALL apply open saves in acceptance order.

#### Scenario: One login's backlog of appends holds another login's save for one turn

- **WHEN** login A has many appends queued, such as observations added to pages
- **AND** login B queues a `remember`
- **AND** the receipt-scope index is ready and login B's save is due
- **THEN** login B's save is applied after at most one more of login A's saves

#### Scenario: A claim does not read the backlog

- **WHEN** two logins have 250 open saves between them, and later 300
- **THEN** a claim reads the same number of index entries in both cases

#### Scenario: A store without the scope index drains in order

- **WHEN** the receipt-scope index of a store is not ready
- **THEN** the drainer applies open saves in acceptance order across every login

### Requirement: Only appends are overtaken, and only by appends and creates

A save SHALL run before an earlier open save of another login only when the earlier save is an append and the later save is an append or a create. The effect SHALL be the one its operation entry declares, recorded at acceptance; a save that may change a declaration, or an append that pins its container's version, SHALL count as an update. A save whose operation declares no effect, and a save accepted before the effect was recorded, SHALL keep strict order with every other login's saves.

#### Scenario: No save runs before another login's earlier create

- **WHEN** login A queues a `remember`
- **AND** login B then queues a save of any kind
- **THEN** login A's create is applied before login B's save

#### Scenario: An update never runs before another login's earlier save

- **WHEN** login A has appends queued
- **AND** login B then queues an `edit_memory`
- **THEN** login B's edit is applied after login A's earlier appends

#### Scenario: An append that makes a collection is not overtaken

- **WHEN** login A queues an `add_record` that makes a new collection
- **AND** login B then queues an `add_record` to that collection
- **THEN** login A's save is applied first

#### Scenario: An append that pins its page's version is not overtaken

- **WHEN** login A queues an observation add that pins its page's hash
- **AND** login B then queues an observation add to that page
- **THEN** login A's save is applied first

#### Scenario: A save accepted by an earlier release keeps strict order

- **WHEN** a save accepted by an earlier release is still open
- **THEN** no later save of another login is applied before it

### Requirement: A labelled row takes its turn as any new row

An append that declares only the field of its row's privacy label SHALL count as an append. An append that carries the label without declaring its field, or that resumes a held row, SHALL count as an update, because an earlier save can decide whether it is accepted.

#### Scenario: A labelled row takes its turn

- **WHEN** login A has several rows with a privacy label queued
- **AND** login B then queues a row with a privacy label
- **THEN** login B's row is applied after at most one of login A's rows

### Requirement: A failed queued save is marked when a later save of its target commits

A queued create or update that fails with nothing committed SHALL record its exact target key and receipt scope. When a covered save of the same scope and key later commits, inline or from the queue, the failed save SHALL be marked, found by an indexed lookup. It SHALL stay failed, keep its arguments and stay listed until it is dismissed or redeemed, or its own call lands. A save that the resend rule queues again SHALL lose its mark.

#### Scenario: A corrected save that queues too marks the failed save

- **WHEN** a queued `remember` save fails with nothing committed
- **AND** the same login's corrected `remember` of the same title queues and then commits
- **THEN** the failed save is marked

#### Scenario: A save of another login does not mark the failed save

- **WHEN** a queued save of login A fails with nothing committed
- **AND** login B commits a save of the same target
- **THEN** login A's failed save is not marked

#### Scenario: A failure that may have committed is not marked

- **WHEN** a queued save fails with an unknown commit outcome
- **AND** the same login commits a save of the same target
- **THEN** the failed save is not marked and still asks for a landing check

#### Scenario: A failed append is not marked

- **WHEN** a queued observation add to a page fails with nothing committed
- **AND** the same login commits another observation on that page
- **THEN** the failed add is not marked

### Requirement: The unsettled block names a later save of a failed save's target

A marked failed save's `unsettled_writes` entry SHALL carry `later_save: true`. The block's summary SHALL name it in a sentence that says a later save wrote the same target, names the review call that reads its content, and asks the agent to check that the target holds it and to send only what is missing. The summary SHALL NOT count it among the saves that are not confirmed; `failed` still counts it. A reader without stored details, and a Cloud cell, SHALL get the not-confirmed sentence.

#### Scenario: A corrected resend answers the failed save

- **WHEN** a queued `remember` save fails with nothing committed
- **AND** the same login then saves a corrected `remember` of the same title, and it commits
- **THEN** the next reply's `unsettled_writes` still names the failed save, with `later_save: true`
- **AND** the summary says that a later save wrote the same target and asks the agent to check that it holds this content
- **AND** the summary does not call the failed save not confirmed, and `failed` still counts it

#### Scenario: A reader without stored details keeps the not-confirmed sentence

- **WHEN** a failed save is marked
- **AND** a login that may not read stored details reads the block
- **THEN** the summary calls the failed save not confirmed, and its entry still carries `later_save: true`

## MODIFIED Requirements

### Requirement: The save at the head of the queue gives up after a set wait

When retryable refusals have held a login's oldest open save for longer than the head wait, the service SHALL end that save as failed once no attempt is running, and move on to that login's next save. The wait SHALL count per save, so saves of other logins applied between its attempts never restart it. `EXOMEM_WRITE_INTAKE_HEAD_WAIT_SECONDS` sets the head wait; the default is 1800 seconds. The failed save SHALL keep its original input, so it can be re-sent.

#### Scenario: A dependency stays down longer than the head wait

- **WHEN** every attempt of a login's oldest open save meets a retryable refusal for longer than the head wait
- **THEN** after its last attempt ends, the save settles failed with that refusal, or, when it is a batch that stored some files, with `SAVE_INCOMPLETE` and that refusal's code in `cause`
- **AND** its commit reads not committed when no attempt reached the commit, and unknown when one did
- **AND** the login's next save is attempted and applied
- **AND** the failed save keeps its arguments and original files until the owner dismisses it

#### Scenario: Two busy saves of different logins each give up on their own wait

- **WHEN** the oldest open saves of logins A and B both meet retryable refusals, and the drainer alternates between them
- **THEN** each save settles failed once retryable refusals have held it for the head wait

#### Scenario: The head wait is not configured

- **WHEN** `EXOMEM_WRITE_INTAKE_HEAD_WAIT_SECONDS` is unset or is not a positive number
- **THEN** the head wait is 30 minutes

### Requirement: The head wait counts only service run time

The head wait SHALL count only time the service ran with the save held, on a clock that stops while the machine sleeps. It SHALL count from the first retryable refusal that the running service saw, so a restart counts the wait again and time while the service was stopped or the machine slept never counts. A run of failed refusal lookups SHALL also count per save.

#### Scenario: A restart starts the head wait again

- **WHEN** a login's oldest open save met a retryable refusal before the service stopped
- **AND** the service starts again after longer than the head wait
- **THEN** the save's next retryable refusal queues it again and does not end it as failed

#### Scenario: A machine sleep does not count

- **WHEN** the machine sleeps for longer than the head wait while a login's oldest open save is held
- **THEN** the save's next retryable refusal after the wake queues it again and does not end it as failed

#### Scenario: A failing refusal lookup ends only its own save

- **WHEN** the refusal lookup of login A's save keeps failing while login B's saves apply between its attempts
- **THEN** login A's save settles failed after its own run of failed lookups reaches the limit
- **AND** login B's saves are applied

### Requirement: Queued saves land once, in arrival order

One drainer in the serving process SHALL apply queued saves through the ordinary dispatcher, as the principal that sent each save. Saves of one login SHALL apply in acceptance order. A contention refusal SHALL leave a save queued until its own head wait ends it. While the synchronous answer is off, or for heavy work or early receipts mode, a new eligible save that arrives while saves are queued SHALL queue at once. A resent save that queues again SHALL queue at the tail.

#### Scenario: Two clients' saves land after the hold ends

- **WHEN** saves from two clients come back queued during a long hold
- **AND** the hold ends
- **THEN** every queued save commits exactly once
- **AND** each client's saves commit in the order they were accepted

#### Scenario: An edit sent after a queued create runs after it

- **WHEN** a `remember` save is queued
- **AND** an `edit_memory` of that page arrives from the same login or from another login while the create is still queued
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

- **WHEN** the synchronous answer is off and saves are queued and not yet applied
- **AND** the owner sends another eligible save
- **THEN** the call returns its queued receipt without waiting the intake wait
- **AND** the save is applied after the earlier ones

### Requirement: Target keys come from results and arguments

A Records save's target key SHALL be the result's collection id with its item key. Another operation's target key SHALL come from its declared target fields. A kept row's target key SHALL be computed from its arguments when the row is written, and a failed queued row's when its failure is written. When the item key cannot be derived, the row SHALL keep only its target collection. A successful save SHALL write to the intake only on a match. A process with no intake store SHALL make no intake lookup.

#### Scenario: A kept row without a target key is not superseded

- **WHEN** a kept row's arguments give no target key
- **THEN** only a redeem or a dismissal closes it

#### Scenario: A save on a machine with no intake store makes no lookup

- **WHEN** a CLI save commits on a vault that has no intake store
- **THEN** the save opens no intake database
