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

#### Scenario: An edit that its action refuses is kept whole

- **WHEN** an `edit_note` names an action and is refused because that action lacks a field, takes another form of it or does not take a field of the call
- **THEN** the intake holds a `kept` row with every argument of the call, for every action
- **AND** the same holds for a `save_evidence` with a text and no name, and for an `edit_plan_item` of a named item
- **AND** a refused preview is not kept

#### Scenario: A text beside an upload is kept

- **WHEN** a `save_source` or a `save_evidence` is refused because it holds a text, files or a transcription beside its `upload`
- **THEN** the intake holds a `kept` row with every argument of the call
- **AND** a refused call that only asks for a send ticket is not kept

#### Scenario: A new body for a page named by its title waits for the page's id

- **WHEN** an `edit_note` with `replace_body` names its page by the title and is refused
- **THEN** its redeem holds a slot for the page's current id in `note`
- **AND** the redeem with that id writes the kept body, where the page did not change after the refusal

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

### Requirement: A queued save is refused when its name moved and no save ahead can have moved it

The intake SHALL begin a bounded reading of the page that each page field names when a call starts, and SHALL NOT delay a save that never reaches an acceptance. When a name leads to another page at the replay, and no save ahead that can have written ended meanwhile, the save SHALL be refused with its input kept and SHALL write nothing. The replay SHALL NOT choose a page. Otherwise the operation SHALL run by name.

#### Scenario: Another page takes the name of the intended page

- **WHEN** a queued save names a page by title or path
- **AND** that page moves and another page takes its name before the replay
- **AND** no save ahead that can have written ended meanwhile
- **THEN** the save is refused, both pages are unchanged, and the refusal names the reference of the intended page

#### Scenario: The refused save is sent again with that reference

- **WHEN** the caller sends the refused save again with the reference that the refusal names
- **THEN** it lands on the intended page

#### Scenario: A save ahead in the queue ended after this one was sent

- **WHEN** a create or a rename that gives another page the name is queued, and then a save that names its page by it
- **THEN** the later save reads the name after the earlier one has run
- **AND** it is refused as ambiguous when two pages hold the name by then

#### Scenario: A save ahead failed without a write

- **WHEN** the only save ahead that ended was refused with nothing written, and another page took the name
- **THEN** the later save is refused and both pages are unchanged

#### Scenario: The queue cannot be read when the name has moved

- **WHEN** the name leads to another page and the queue cannot say whether a save ahead ended
- **THEN** the save writes nothing, stays queued and is retried until the head wait ends it

#### Scenario: The page is gone at the replay

- **WHEN** the page that a queued save named no longer exists, and no page or only a withheld page holds the name
- **THEN** the save gets the refusal of a name that leads nowhere, the same in both cases, with its input kept

#### Scenario: A second page gets the same title

- **WHEN** a queued save names a page by title and another save gives that title to a second page
- **THEN** the save is refused as ambiguous and both pages are unchanged

#### Scenario: Only a Source holds the title when an edit is sent

- **WHEN** an edit that queues names a title that only a Source holds
- **THEN** no page is kept for it, and it runs on the note that has the title at the replay

#### Scenario: A save that gave up is sent again

- **WHEN** a queued save gave up, its name moved to another page, and the caller sends the save again
- **THEN** the save lands on the page that has the name when it is sent again

#### Scenario: The page is renamed while the save waits to be accepted

- **WHEN** a save waits for a busy boundary and its page loses the name to another page during the wait
- **AND** no save ahead that can have written ended meanwhile
- **THEN** the accepted save is refused at the replay

#### Scenario: The call has spent its time before the save is accepted

- **WHEN** a save queues because its call has no time left
- **THEN** the save still keeps the page that its call named

#### Scenario: A withheld copy of the page

- **WHEN** a page that the caller may not see holds the same reference as the intended page or the page that took its name
- **THEN** the save gets the same answer as without that copy

#### Scenario: A save that does not queue

- **WHEN** a save applies at once while the reading of its page is still blocked
- **THEN** the save answers without waiting for the reading
- **AND** the reading stops when it is released

#### Scenario: Saves queue together

- **WHEN** several saves queue at one moment and their readings compete for the same resources
- **THEN** each reading waits its turn within its bounded time and each save keeps its page

### Requirement: One writer records each exit of a covered save

The write-intake seam SHALL record every synchronous outcome of a covered save, because only it knows whether the save queued, whether authority refused it, whether it runs as a replay and whether the caller still waits. It SHALL write no row for a busy refusal that the absorb loop retries, for a save that the drainer owns, or for any exit of an intake replay. A covered call that leaves with a proven full apply SHALL write no row.

#### Scenario: An absorbed busy retry leaves no row

- **WHEN** a covered save meets a busy store
- **AND** the store frees within the inline absorb
- **THEN** the save commits
- **AND** the intake holds no row for it

#### Scenario: A save that the drainer owns and that commits leaves no kept row

- **WHEN** early receipts mode is on and the owner sends an eligible keyed save while the drainer runs
- **AND** the drainer applies the save
- **THEN** the intake holds its queued row and no `kept` row for it

#### Scenario: A busy answer is one kept row and no queued row

- **WHEN** an interactive save's absorb ends at W with its store request not taken
- **THEN** the intake holds one `kept` row for it, written by one upsert
- **AND** the intake holds no queued row for the attempt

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

The reply to a refused covered save SHALL lead with "Not saved: <reason>." and say that a copy is kept for recovery and not retried on its own; its text SHALL NOT carry the reference. It SHALL carry `kept` with that reference and the complete `review.redeem_save` call, leaving a key-named edit's `record` or `plan_item` override for the row's current `id`. It SHALL NOT say the save was saved or queued. Codes, request ids and the row's state SHALL go in the diagnostics part.

#### Scenario: A note refusal on an idle vault names the kept input

- **WHEN** the owner sends a `create_note` call that its schema refuses
- **AND** no other save is waiting
- **THEN** the reply leads with "Not saved:", the reason and the sentence that the input is kept
- **AND** the reply carries `kept` with its reference and a complete `review.redeem_save` call, and the text names no reference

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

- **WHEN** a covered save is refused inside W, or the call answers busy
- **THEN** the reply names the refusal or the busy answer, the reference is in the reply, and the row is marked told
- **AND** the row counts in `unsettled_writes` and the notice only after 600 s

#### Scenario: A row written after the caller stopped waiting has no grace

- **WHEN** a save that answered "Not confirmed yet" then fails in the serving process's drainer
- **THEN** the sending login's next reply carries the notice for it, because the drainer updates the counts on its own transition

### Requirement: A busy save that the intake cannot queue is kept

A busy covered save that the intake does not queue SHALL be kept as a `kept` row: a save with no idempotency origin or with signed-link files, an operation that does not queue when busy, and a process with no drainer. The busy Records declared-value refusal SHALL be kept and SHALL hold no candidate.

#### Scenario: An unkeyed busy save is kept

- **WHEN** the store is busy and the owner sends a covered save with no idempotency key from the CLI
- **THEN** the reply leads with "Not saved:" and names a kept reference
- **AND** the intake holds the save's full arguments

#### Scenario: A busy declared-value refusal is kept

- **WHEN** the store is busy and the owner sends a Records value that the collection does not declare
- **THEN** the call returns that refusal with a kept reference
- **AND** the save is not queued and no candidate is held

### Requirement: A covered save answers within the answer budget

While the synchronous answer is on, a covered save in the serving process SHALL answer with its own outcome within the answer budget W from entry: applied, refused with its reason, or busy. W SHALL be configuration, 1000 ms by default. The save SHALL absorb a busy store inline and queue no row. A request that the store took waits up to the ceiling; a save with no store request runs to its end once it holds the boundary. A success SHALL be the save's own reply, under the caller's own request.

#### Scenario: An edit by row id commits inside the budget

- **WHEN** the store frees within W of entry
- **AND** the owner sends `edit_record` naming the row by its versioned row id
- **THEN** the reply is the edit's own success reply, within W of entry
- **AND** it names no reference to poll

#### Scenario: A record added after a short hold gets the full reply

- **WHEN** the owner sends `add_record` while the store is busy
- **AND** the store frees within W of entry
- **THEN** the reply is the full `add_record` reply, as a direct call gives
- **AND** the intake holds no row for the save

#### Scenario: A refusal inside the budget is the reply

- **WHEN** a covered save meets a busy store, the store frees within W of entry and the command then refuses the save
- **THEN** the reply leads with "Not saved:", the reason and the kept reference

#### Scenario: The inline absorb never outlasts the budget

- **WHEN** the intake wait is longer than W and a covered save meets a busy store
- **THEN** the absorb ends no later than W
- **AND** the save is answered within W of entry plus the kept-write bound of its answer, plus the store's creation on the vault's first refused save, applied, refused or busy

#### Scenario: Stdio and the CLI absorb up to W while the switch is on

- **WHEN** the synchronous answer is on and a covered save meets a busy store on stdio or the CLI
- **THEN** it absorbs up to W and no longer, where today it absorbs up to 40 s
- **AND** past W it returns the busy refusal with its content kept and no notice

### Requirement: The synchronous answer is behind one switch

The synchronous answer SHALL run only while `EXOMEM_SYNCHRONOUS_SAVE_ANSWER` is on. The switch SHALL default to off until the measurement gate passes and the changes that shorten store holds have landed. Off, a busy covered save SHALL behave as `unify-durable-write-receipts` specifies, and stdio and the CLI SHALL keep today's absorb. Kept rows, redeem and the kept caps SHALL NOT depend on the switch.

#### Scenario: Off, a busy save queues as before

- **WHEN** the switch is off and the store is busy
- **AND** the owner sends an eligible keyed covered save
- **THEN** the intake queues it and the reply is the accepted reference

#### Scenario: Off, stdio and the CLI keep today's absorb

- **WHEN** the switch is off and a keyed write meets a busy store on stdio or the CLI
- **THEN** it absorbs as it does today, not capped at W

#### Scenario: Kept rows do not depend on the switch

- **WHEN** the switch is off and a covered save is refused uncommitted
- **THEN** the reply names a kept reference and the intake holds a `kept` row

#### Scenario: The default turns on only after the held-store gate

- **WHEN** the measurement gate replays store holds drawn from a distribution recorded privately from a real install
- **THEN** the switch may default to on only if at most 1% of covered saves answer busy and at most 0.1% answer "Not confirmed yet"
- **AND** no save applies after its call answered refused or busy
- **AND** under steady load p95 time to answer is at most W plus 200 ms

### Requirement: A busy answer is a refusal that keeps the input

A save that cannot commit inside W SHALL answer with the existing MCP refusal envelope and no new field: `error.code` `COLLECTION_STORE_BUSY` and `error.message` "Not saved: Evermatter is busy. Your input is kept." The kept reference SHALL be in diagnostics. The producer SHALL state its wait as `retry_after_ms`, from 1000 to 30000 ms. The reply SHALL NOT call the save queued or accepted.

#### Scenario: A hold longer than the budget answers busy

- **WHEN** a store hold lasts longer than W
- **AND** the owner sends a covered save through MCP
- **THEN** within W plus the kept-write bound, plus the store's creation on the vault's first refused save the reply is the refusal with `error.code` `COLLECTION_STORE_BUSY` and the message "Not saved: Evermatter is busy. Your input is kept."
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
- **THEN** the reply is the busy refusal "Not saved: Evermatter is busy. Your input was not kept, because" and the cap
- **AND** it carries the same retry, which the agent sends again with the same arguments

#### Scenario: A busy answer whose kept write missed says the input was not kept

- **WHEN** a covered save meets a hold longer than W and the kept write misses its bound
- **THEN** the reply is the busy refusal "Not saved: Evermatter is busy. Your input was not kept."
- **AND** it carries the same retry, and its diagnostics carry `kept: unavailable`

### Requirement: A busy answer releases the save's retry binding

A busy answer SHALL delete the save's idempotency claim after it writes the kept row, and SHALL hold no retained outcome, so an identical resend runs as a new call. The resend that commits SHALL settle the kept row as applied, unless "A kept save closes only with its whole input" keeps it.

#### Scenario: An identical resend after a busy answer runs

- **WHEN** a covered MCP save answered busy
- **AND** the owner sends the identical call within 600 s and the store is free
- **THEN** the call runs and commits, and no retained busy refusal answers it
- **AND** the kept row closes as applied

#### Scenario: A crash between the kept row and the claim delete adds no second row

- **WHEN** the process dies after the kept row is written and before the claim is deleted
- **THEN** the sweep's row for that claim is the same row, by the same upsert key
- **AND** the intake holds one row for the attempt

### Requirement: An identical resend settles its kept row

A covered save that commits SHALL close a `kept` row of its own caller scope with the same command and argument digest as applied, and clear its arguments, found by one point lookup, unless "A kept save closes only with its whole input" keeps it. Another save to the same target MAY only supersede it. No save SHALL settle a row whose last refusal came after it landed. A resend that is refused again SHALL change only the row's attempt count.

#### Scenario: A resend after a busy answer settles the row

- **WHEN** a save answered busy and its row is `kept`
- **AND** the owner sends the identical call and it commits
- **THEN** the row closes as applied with its arguments cleared
- **AND** the next reply names no unsettled save for it

#### Scenario: A save that sets more to the same target supersedes

- **WHEN** an `edit_record` that sets one field answered busy and its row is `kept`
- **AND** a later `edit_record` to the same row that sets that field to the same value and another field too commits
- **THEN** the row is superseded and keeps its arguments
- **AND** a later `edit_record` that sets that field to another value leaves it open

#### Scenario: A refusal after the landing stays open

- **WHEN** a save landed, and the same content is refused once more before the landing settles its kept rows
- **THEN** the row of the later refusal stays open, also where the landing's reply is a replay or the receipt of a queued save

### Requirement: A landing that could not close its kept row closes it later

A `kept` row SHALL record the claim that the same call takes when it is sent again. Where a landing could not close the row, the sweep SHALL close it as applied when that claim proves a whole landing after the row's last refusal. No other evidence SHALL close the row this way: a call that takes no claim, another caller's identical call and an earlier landing leave it open. A row that holds files SHALL stay open, because the claim does not name their bytes.

#### Scenario: The sweep closes the row of a save that landed

- **WHEN** a kept save without files is sent again and commits, and the write that settles its row runs out of its bound
- **THEN** the save's reply still says that it is saved
- **AND** the next sweep closes the row as applied, and later replies name no unsettled save for it

#### Scenario: A later refusal of the same call stays open

- **WHEN** a save landed, and the same call is sent again later and refused
- **THEN** the earlier landing does not close the row of the later refusal

#### Scenario: A kept file outlives a landing of other bytes

- **WHEN** a save with a file is sent again, its link serves other bytes, and the write that settles its row runs out of its bound
- **THEN** the sweep leaves the row open and keeps the first file
- **AND** the first file goes only when its own bytes are saved or the row is dismissed

### Requirement: A landed save of files closes its kept row later only by its reply

A row that holds no file, and whose save sends files, SHALL close by the claim of a later landing only where the claim still holds the save's reply. Without that reply, nothing says whether an earlier copy answered for a file and lacks its text or a field. A correction and an owner-only Source without an adoption key or import ID SHALL need no reply. An import ID held only with the upload counts as none.

#### Scenario: A file save sent again loses its reply

- **WHEN** a save whose files were never fetched is kept and sent again, and that landing loses its reply
- **THEN** the sweep leaves the row with its input
- **AND** its redeem finds the files stored, and names what the vault lacks or closes the row

#### Scenario: A correction with a file loses its reply

- **WHEN** a source correction with a file is sent again, where the row holds no file, and that landing loses its reply
- **THEN** the claim closes the row, because a correction never answers from an earlier copy

### Requirement: A redeem writes nothing when its save landed or may have landed

A redeem of a `kept` row that holds no file, also a superseded one, SHALL read the claim that the row records before it sends. It SHALL write nothing when the claim proves a landing after the row's last refusal, or cannot rule one out. A save of files that can answer from an earlier copy, whose claim holds no reply for them, is sent, as "A landed save of files closes its kept row later only by its reply" says.

#### Scenario: A superseded row counts from the save that superseded it
- **WHEN** a kept row that holds no file is superseded, and a redeem reads its claim
- **THEN** only a landing after the superseding save counts, because the row keeps no time of its refusal
- **AND** the sweep leaves the row alone

#### Scenario: A redeem before the sweep writes nothing

- **WHEN** a kept save has landed, and the agent redeems its row before a sweep has closed it
- **THEN** the reply says that the save was applied earlier and that nothing was written now
- **AND** the row closes as applied

#### Scenario: A correction after the landing

- **WHEN** a redeem carries a correction for a save that has landed already
- **THEN** the reply says that the correction was not saved, and how to save it

#### Scenario: The same save may have landed

- **WHEN** the call was sent again after the row's last refusal, and its claim proves neither a whole landing nor none
- **THEN** the redeem is refused, writes nothing, and the row keeps its input
- **AND** the reply says to read the target once and, where it does not hold the save, to send the same call again, or only what is missing where the claim shows a landing in part

#### Scenario: A superseded save landed after all

- **WHEN** a later save superseded a kept row, and the row's own call was then sent again and landed
- **THEN** a redeem of the row writes nothing and says that the save was applied earlier

### Requirement: A redeem waits while the row's own call runs

A redeem that reads the claim of its row SHALL answer a retryable busy refusal while that call still runs or waits in the queue, under any key, and when it cannot read the claim. With no recorded claim, or one that is gone, it SHALL send, and a save that landed unseen may be written again.

#### Scenario: The call was sent again and still runs

- **WHEN** a kept save is sent again, and the agent redeems its row while that call runs
- **THEN** the redeem gets a retryable busy refusal, writes nothing, and the row stays kept

### Requirement: A redeem of a kept file sends it without a landing check

A redeem of a row that holds files SHALL send them without the check of the claim, because the claim does not name their bytes. If its outcome is unknown, the row SHALL keep its files and wait for the owner's settlement.

#### Scenario: Another file holds the name

- **WHEN** a kept Evidence file is redeemed, and the vault already holds another file under its name
- **THEN** nothing is written over that file, and the reply says that the outcome is not known
- **AND** the row keeps its file until the owner settles it

### Requirement: A save answers busy at once when waiting cannot help

Each client login SHALL hold at most 2 parked-writer slots, configurable, and the process at most half its tool worker pool. A covered save SHALL answer busy at once, without waiting, when the share for its login or the process cap is full, or when the boundary has been held longer than W. It SHALL keep its input and queue nothing. The absorb SHALL hold a tool worker for at most W.

#### Scenario: A save past its login's share answers at once and reads still answer

- **WHEN** one client login holds two parked covered saves
- **AND** the same login sends a third covered save
- **THEN** the third save answers busy at once and its row is `kept`
- **AND** reads from every client still answer

#### Scenario: A save past the process cap answers at once

- **WHEN** the parked-writer slots of the process are full
- **AND** another login sends a covered save
- **THEN** the save answers busy at once and its row is `kept`

#### Scenario: A save past a cap is not queued

- **WHEN** a covered save answered busy because of a cap
- **THEN** the intake holds it as a `kept` row and not as a queued one
- **AND** the drainer applies nothing for it after the hold ends

#### Scenario: A long-held boundary answers without waiting

- **WHEN** the boundary has been held for longer than W
- **AND** the owner sends a covered save
- **THEN** the call answers busy without waiting

#### Scenario: One login's excess does not take another's slots

- **WHEN** one login sends covered saves faster than its share lets it park
- **AND** another login sends one covered save while the process cap has room
- **THEN** the other login's save parks inside its own share and answers applied when the store frees within W

#### Scenario: An absorb frees its worker at W

- **WHEN** a parked covered save reaches W with its store request not taken
- **THEN** the call answers and releases its tool worker, held for at most W plus the kept-write bound, plus the store's creation on the vault's first refused save

### Requirement: An interactive covered save never queues

While the synchronous answer is on, an interactive covered save SHALL queue no intake row; where another requirement here says a busy save queues, it runs inline. One deadline, W from entry, SHALL bound its contention wait, its capture-line wait and the store's take of its request. If the store has not taken the request by W, the store SHALL drop it, and the call SHALL answer busy and write the kept row by one upsert.

#### Scenario: A save the store has not taken by W answers busy

- **WHEN** a hold keeps the boundary longer than W
- **AND** the owner sends an interactive covered save
- **THEN** the call answers busy within W plus the kept-write bound, plus the store's creation on the vault's first refused save and its row is `kept`
- **AND** the intake holds no queued row for it, and after the hold ends the vault holds no write for it

#### Scenario: The capture line wait ends at W

- **WHEN** a covered save waits in the capture line and W ends
- **THEN** the wait ends at W, not after 40 s
- **AND** the call answers busy with its input kept

#### Scenario: A queued row does not hold an interactive save

- **WHEN** a heavy-work row is queued and the owner sends an interactive covered save
- **THEN** the save does not wait for the row
- **AND** the row stays queued and the save answers within W

### Requirement: A save whose request the store took is waited for up to a ceiling

A save SHALL have started only when the store took its request or, with no store request, when it holds the boundary; then it runs to its end. When W ends after the store took the request, the call SHALL wait until the ceiling C from entry, 3000 ms by default, configurable. An outcome inside C SHALL be the reply. Past C the reply SHALL lead with "Not confirmed yet" and name the open receipt, and its outcome SHALL reach the caller's next call. A taken request SHALL NOT be recalled.

#### Scenario: A request that ends between the budget and the ceiling is answered

- **WHEN** the store took a covered save's request before W ended
- **AND** it commits after W and before C
- **THEN** the reply is the save's own success reply

#### Scenario: A request that outlives the ceiling answers not confirmed yet

- **WHEN** the store took a covered save's request and it is still running at C
- **THEN** the reply leads with "Not confirmed yet" and carries a `queued_write.ref`
- **AND** the next call carries its outcome once it settles

#### Scenario: A request still waiting at W has not started

- **WHEN** a covered save is in the capture line or the store's request line at W, with its request not taken
- **THEN** it answers busy and starts nothing

#### Scenario: A save with no store request runs to its end

- **WHEN** a covered save does not route to the store, as for a file-backed collection, and it holds the boundary before W ends
- **THEN** it runs to its end and the reply is its own outcome
- **AND** W bounded only its wait for the boundary

### Requirement: No covered save applies after its call answered refused or busy

No interactive covered save SHALL apply after its call answered anything other than applied, "Not confirmed yet", or the bare `MUTATION_ACKNOWLEDGEMENT_PENDING` refusal where no receipt exists. The intake SHALL hold no queued row for an interactive save, so no replay can run for it.

#### Scenario: A released hold applies nothing for a busy answer

- **WHEN** a covered save answered busy while a hold lasted
- **AND** the hold ends and the drainer runs
- **THEN** the vault holds no write for that save

#### Scenario: No queued row exists for an interactive save

- **WHEN** an interactive covered save answers refused or busy
- **THEN** the intake holds no queued or applying row for it
- **AND** it holds at most the one `kept` row

#### Scenario: A client that leaves ends the call by the same deadlines

- **WHEN** a client's connection ends while its save absorbs
- **THEN** the call ends by the same deadlines and queues no row
- **AND** a request that the store took finishes with its outcome in the claim

### Requirement: Heavy work and early receipts mode keep their queued receipts

A fetched multi-file Source batch and a file upload SHALL keep their progress receipts and upload custody, and the answer budget SHALL NOT apply to them. Early receipts mode SHALL keep its queued receipt as an opt-in mode outside the budget. The drainer and the intake queue SHALL serve only open receipts, explicit heavy work and early receipts mode.

#### Scenario: A multi-file Source batch still answers with its receipt

- **WHEN** the owner sends a fetched multi-file Source batch
- **THEN** the reply is its progress receipt, as `unify-durable-write-receipts` defines
- **AND** the answer budget neither refuses nor drops the batch

#### Scenario: Early receipts mode still queues before dispatch

- **WHEN** early receipts mode is on and the owner sends a covered save
- **THEN** the save queues before dispatch and the reply is its accepted reference
- **AND** the answer budget neither refuses nor drops it

### Requirement: One settler settles each open receipt

The seam SHALL write an uncertain save's open receipt before it marks the store request abandoned, then check whether the request finished. While the request still runs here, the receipt SHALL hold the queue's head. A late commit SHALL settle the receipt as applied only when it landed whole. A late uncommitted refusal SHALL settle nothing and leave the receipt to the drainer, whose replay under the same identity is safe. Every settlement SHALL be conditional on the row's state and generation.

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
- **AND** queued rows of heavy work are behind the receipt
- **THEN** the drainer replays nothing until the request ends
- **AND** an interactive save sent meanwhile queues nothing and answers within W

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

#### Scenario: A claim that a busy answer deletes writes no second row

- **WHEN** a busy answer writes its kept row and deletes the claim
- **THEN** the claim site writes no second row

### Requirement: A keyed save's claim carries its arguments until its outcome is known

A keyed covered save SHALL store its arguments, up to 4 MiB, and its receipt vault root on its idempotency claim when the claim is inserted. The terminal update SHALL clear both. One idempotency identity SHALL NOT have both an open receipt and a `kept` row.

#### Scenario: A committed keyed save leaves no arguments

- **WHEN** a keyed covered save commits
- **THEN** its claim's terminal record holds no arguments and no receipt vault root
- **AND** the intake holds no row for it

### Requirement: An unknown outcome is checked, then kept for the owner

`MUTATION_OUTCOME_UNKNOWN` SHALL first take the target check of the operation's effect kind. A match SHALL settle the row as applied; a kept row keeps its arguments. A create whose target is missing within the sweep window SHALL be `failed` with `committed: false`. Every other case SHALL be a `failed` row marked outcome unknown, with its arguments, that no redeem runs. Its reply SHALL lead with "Not confirmed:" and name the title.

#### Scenario: An unknown edit whose fields match settles as applied

- **WHEN** a covered edit ends with `MUTATION_OUTCOME_UNKNOWN` at the seam
- **AND** every field it sent holds exactly the sent value
- **THEN** the row is applied and marked inferred, and a kept row keeps its arguments

#### Scenario: An unknown edit that says more than its fields waits for the owner

- **WHEN** a save with an unknown outcome gave a body, an effective date or a link beside its fields
- **AND** every field holds exactly the sent value
- **THEN** the row stays marked outcome unknown with its arguments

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

#### Scenario: A resend arrives while the sweep ends the claim

- **WHEN** a sweep reads how a dead save ended, and the same call is sent again
- **AND** the sweep ends the claim before the call's own wait runs out
- **THEN** the call waits for that end, and then saves or answers from what the intake holds for it
- **AND** a call that saves leaves no open failed row for the dead save

#### Scenario: A resend waits for a send that ends unknown

- **WHEN** a call waits for an equal send that is running, and that send ends with an unknown outcome
- **THEN** the waiting call answers `MUTATION_OUTCOME_UNKNOWN` and does not save

#### Scenario: Another resend saves while a resend reads the intake

- **WHEN** a call finds that an equal send ended unknown, and reads the intake for it
- **AND** another equal send takes the key meanwhile and also ends unknown
- **THEN** the call answers `MUTATION_OUTCOME_UNKNOWN` and does not save, because it may replace only the send that it found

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

### Requirement: Snapshot checks run before the save runs

Before a Records or store-owned Planning save runs, the service SHALL check unknown and required fields and the named row and its stated version against the served snapshot, except on a Cloud cell whose switch is off. It SHALL refuse only when a snapshot is served and no open save, queued or in flight here, could change it. A save adding fields or a collection SHALL count as a declaration change, and a save naming the row as a change of its stated version. Each refusal SHALL keep the save.

#### Scenario: An unknown field beside an in-flight save is refused at once

- **WHEN** earlier saves are in flight and none of them changes the collection's declaration
- **AND** the owner sends `add_record` with a field that the collection does not declare
- **THEN** the call returns that refusal with a kept reference
- **AND** the save does not run

#### Scenario: An edit of a row that does not exist is refused at once

- **WHEN** earlier saves are in flight
- **AND** the owner sends `edit_record` naming, by a versioned row id or `{record_id, item_version}` JSON text, a row that the snapshot does not hold
- **THEN** the call returns `ITEM_NOT_FOUND` with a kept reference
- **AND** the save does not run

#### Scenario: A stated stale version is refused at once

- **WHEN** earlier saves are in flight and none of them names the row
- **AND** the owner sends `edit_record` with a versioned row id, or `{record_id, item_version}` JSON text, whose version the snapshot shows changed
- **THEN** the call returns `STALE_ITEM` with the current id and a kept reference
- **AND** the save does not run

#### Scenario: An in-flight add with new fields lets a save that uses them run

- **WHEN** an in-flight `add_record` declares a new field through `new_fields`
- **AND** the owner sends an `add_record` that sets that field
- **THEN** the save runs and is not refused for an unknown field

#### Scenario: A save with no served snapshot is checked by the command

- **WHEN** no snapshot is served for the collection
- **AND** the owner sends `add_record` without a required field
- **THEN** the save runs
- **AND** the command refuses it, and the row keeps its content

### Requirement: `review.redeem_save` runs a kept save with its corrections

`manage_memory` SHALL take `review.redeem_save` with `ref` and `overrides`, under a receipt read's scope check. It SHALL merge the overrides into the stored arguments, drop fields set to null and validate the merged call with the tool's own rules. It SHALL dispatch the call through `invoke_command` as the target command, under that command's authorization, read-only guard and egress filter, as a keyed save that never queues.

#### Scenario: A redeem with a correction commits once

- **WHEN** a kept `add_record` failed because one value has the wrong type
- **AND** the agent calls `review.redeem_save` with the reference and the corrected value
- **THEN** the record commits once
- **AND** the row is `applied` and holds no arguments

#### Scenario: A null override removes a field

- **WHEN** a kept save failed because of a field that the operation does not take
- **AND** the agent redeems it with that field set to null
- **THEN** the merged call carries no such field and commits

### Requirement: A redeem closes its row or keeps it

A redeem that succeeds SHALL close its row, unless "A kept save closes only with its whole input" keeps it. A redeem that is refused SHALL return the row to `kept`.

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

Only one redeem of a row SHALL run at a time, named by reference and overrides. The same redeem again SHALL return the first outcome, unless a lost reply gave it a new key. Another redeem of that row while one runs SHALL get a retryable busy refusal. A redeem of an `applied` row, other than its own, SHALL write nothing and report `mutated: false`. A dismissed, unknown or foreign reference SHALL get one not-found answer. A superseded row SHALL stay redeemable under the redeemed-edit version rule.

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

An `update` row SHALL record its resolved target and guard values. A redeem that resolves to it SHALL send them in the entry's guard paths, dropping what each replaces, or check them just before dispatch where the leaf has no guard; one that resolves to another row SHALL run as a new edit of it. The redeem SHALL be refused when the target changed since, when the overrides state another version of it, or, outside collection rows, when the keep recorded none and the kept call states none.

#### Scenario: A redeem of an edit whose target changed refuses

- **WHEN** a kept `edit_record` sets a row's `status`
- **AND** another save changed that row after the edit was kept
- **AND** the agent redeems the kept edit
- **THEN** nothing is written and the reply shows the row's current `status`
- **AND** it says that a new edit with the wanted values closes the kept row

#### Scenario: A new edit closes the row that the redeem refused

- **WHEN** a redeem was refused because the target changed
- **AND** the agent sends a new `edit_record` that makes the same change to the row, and it commits
- **THEN** the kept row is superseded and leaves `unsettled_writes`

#### Scenario: A new edit of a plan item closes the refused row only with the same change

- **WHEN** a redeem of a kept `edit_plan_item` was refused because the item changed
- **THEN** the reply says that a new edit that makes the same change replaces the kept row
- **AND** a new edit that sets only some of the kept fields leaves the row in `unsettled_writes`
- **AND** a new edit that sets them all to the kept values supersedes it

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
- **AND** a new `bulk_upsert` of the same rows to that collection that commits supersedes the kept row

#### Scenario: A page edit that states its version lands although the keep did not read the page

- **WHEN** the keep had no time to read the page of an `edit_note` that names it by its page id
- **AND** the agent redeems it with a corrected old text
- **THEN** the edit commits while the page still has the content that the id names, and writes nothing once the page changed

#### Scenario: A redeem of an edit whose target is unchanged commits

- **WHEN** a kept edit's target has not changed since the edit was kept
- **AND** the agent redeems it with a corrected value
- **THEN** the edit commits on that version of the target

### Requirement: A collection-row redeem whose keep read no version is held to the version its call states

Where the keep's read failed, a kept Records or Planning row edit records no version and may record no target. Its redeem SHALL read the kept call's target key at redeem time, and SHALL write nothing where that read fails. It SHALL hold the edit to the version that the kept call states, else, unless a later save wrote the row, to the one that the merged call states, and the leaf's guard SHALL refuse a stale one inside the commit. Otherwise it SHALL write nothing.

#### Scenario: A filled row id lands when the keep read no version

- **WHEN** a kept `edit_record` named its row by its record id, and the keep could not read the row
- **AND** the agent redeems it with `record` set to the row's current versioned id
- **THEN** the edit commits on that version
- **AND** the row closes as `applied` and is no longer listed as kept

#### Scenario: A stale filled row id is refused at commit

- **WHEN** a kept `edit_record` named its row by its record id, and the keep could not read the row
- **AND** another save changed the row, and the agent redeems it with `record` set to the row's id from before that save
- **THEN** nothing is written, the newer values stay, and the reply says that the row changed after the save was kept
- **AND** the row stays kept

#### Scenario: A redeem that names another row runs as a new edit of it

- **WHEN** a kept `edit_record` named its row by its record id, and the keep could not read the row
- **AND** the agent redeems it with `record` set to another row's versioned id
- **THEN** the edit commits on that row as a new edit would, and the kept row stays
- **AND** where the kept call's key cannot be read at redeem time either, nothing is written

#### Scenario: A version that the kept call stated holds the redeem

- **WHEN** a kept `edit_record` named its row by a versioned id, and the keep could not read the row
- **AND** the agent redeems it with a corrected value
- **THEN** the edit commits on that version while the row is unchanged, and writes nothing once another save changed it

#### Scenario: A filled row id does not redeem over a later save when the keep read no version

- **WHEN** a kept `edit_record` named its row by its record id, and the keep recorded the row's target but could not read its version
- **AND** a later save wrote that row, and the agent redeems the kept row with `record` set to the row's current versioned id
- **THEN** nothing is written, the later save's values stay, and the reply says that Evermatter could not verify the version of this kept save
- **AND** the row stays kept

### Requirement: A redeem never turns a key into a version

A kept edit that named its row by a key alone, such as a record id, stated no version. Its `kept.redeem` SHALL leave the `record` or `plan_item` override for the agent to fill with the row's current `id`, which the key refusal points to and `query_records` returns. The redeem SHALL write no version into the call, so a call without that override meets the key refusal again. Where the keep recorded the row's version, the redeem SHALL commit only if the row is unchanged since then.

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

- **WHEN** the keep recorded the row's version, and another save changed the row after the edit was kept
- **AND** the agent redeems it with `record` set to the row's current versioned id
- **THEN** nothing is written, and the reply says that the row changed after the save was kept and shows its current values

### Requirement: A refused redeem shows the current values

A redeem refused under the redeemed-edit version rule SHALL write nothing and leave the row as it was. Its reply SHALL say that the target changed after the save was kept, SHALL NOT advise a retry with the current id, and SHALL name a new edit as what closes the row only where one can. It SHALL show the current values of the fields that the row sets which the target's read decision and the caller's egress filter both pass, and name each withheld field without its value.

#### Scenario: A corrected place needs a dismissal

- **WHEN** a kept `edit_note` that names its place by an old text or a heading is redeemed after the page changed
- **THEN** the reply says that a new edit in another place leaves the row listed, and to dismiss it then
- **AND** where the memory takes no dismissal yet, it leaves out the dismissal

#### Scenario: A row that no new edit is sure to close says how it ends

- **WHEN** the keep had no time to read the page of an `edit_note` that names it by its title, and the agent redeems it
- **THEN** nothing is written, and the reply says that the row stays listed until the person dismisses it and names the call that prepares the dismissal
- **AND** where the memory takes no dismissal yet, it says only that the row stays listed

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
- **THEN** the sweep closes the row as `applied` and clears its arguments, unless "A kept save closes only with its whole input" keeps it

#### Scenario: A redeem cut short mid-call follows the claim rule

- **WHEN** a redeem's process dies while its claim is `executing`
- **THEN** the sweep settles the row by the commit evidence, then by the target, else as outcome unknown
- **AND** commit evidence without a reply leaves a row of files open where "A reply that cannot say what was left out keeps the row" or "A redeem sends every kept file before its row closes" keeps it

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

A crash or outcome-unknown row written without arguments SHALL take its target key from those arguments before they are dropped. The target lookup of a successful covered save SHALL also match a row without arguments that a `not_landed` settlement left, and SHALL supersede it. Such a row holds nothing to compare, so only the identical save SHALL supersede it.

#### Scenario: A resend that lands closes a row without arguments

- **WHEN** a `not_landed` row without arguments has a target key
- **AND** the agent sends the save again and it commits
- **THEN** the row is superseded and leaves `unsettled_writes` and the notice

#### Scenario: Another edit leaves a page or plan row without arguments open

- **WHEN** a `not_landed` row without arguments was an `edit_note` or an `edit_plan_item`
- **AND** another edit of the same page or plan item commits
- **THEN** the row stays in `unsettled_writes` and the notice
- **AND** the identical edit supersedes it when it commits

#### Scenario: A row without arguments or target key waits for the owner

- **WHEN** a `not_landed` row without arguments has no target key
- **THEN** it says "Input not kept. Send the save again once; this entry stays until the owner removes it."

### Requirement: A later save to the same target supersedes a kept row

A successful covered save SHALL use one point lookup for its target and scope in the intake index. A matching row that meets the next requirement SHALL leave the notice and unsettled list. It SHALL remain in review with its arguments and redeem. The notice and unsettled list SHALL ask the reader to compare an open kept save with any later save before sending it again.

#### Scenario: A later row with the same natural key supersedes the kept row

- **WHEN** an `add_record` was kept
- **AND** a later `add_record` to the same collection and natural key that sets the same values commits
- **THEN** the kept row is superseded and leaves `unsettled_writes`
- **AND** owner review still lists it with its arguments

#### Scenario: A missed match stays visible

- **WHEN** a save to the same target commits without finding the kept row
- **THEN** the kept row stays in `unsettled_writes`
- **AND** its entry says that a later save may already hold it and to check before redeeming

### Requirement: A later save supersedes a kept row only when it holds every value of the row

A later save SHALL supersede a kept row only for the same kind of save on the same target, with the same names and equal JSON values. Types, capitals and list order count. Only fields of a table row may be added, and how a new collection starts. The next requirement permits one correction. A row kept without input SHALL be superseded only by its identical call. Identical calls that name a page renamed between them are outside this guarantee.

#### Scenario: An unrelated edit of the same page or plan item leaves the row listed

- **WHEN** an `edit_note` that replaces one line of a page was kept
- **AND** a later `edit_note` that changes another line of that page commits
- **THEN** the kept row stays in `unsettled_writes` and the notice
- **AND** an `edit_plan_item` that was kept with a new status stays there after a later edit of that item sets only its title

#### Scenario: Another note or Source under the same title leaves the refused one listed

- **WHEN** a `create_note` or a `save_source` was refused for an argument that saves nothing, and kept
- **AND** one with the same title and another text commits
- **THEN** the kept row stays in `unsettled_writes`
- **AND** one with the same title and the same text supersedes it

#### Scenario: A value in another form leaves the row listed

- **WHEN** a kept save gave a date, a unit, a place, a heading or a number under a name of its own
- **AND** a later save of that target holds it only in its text, under another name, with other capitals or as another JSON type
- **THEN** the kept row stays in `unsettled_writes`

#### Scenario: A value that the later save leaves out keeps the row listed

- **WHEN** a save was refused for an argument that its tool does not take, or for a `kind` that does not exist, and kept
- **AND** the same save without that value commits
- **THEN** the kept row stays in `unsettled_writes`

#### Scenario: Another kind of save leaves the row listed

- **WHEN** a retraction of a row was refused and kept, and a later edit of that row commits
- **THEN** the kept row stays in `unsettled_writes`
- **AND** a batch of edits that was kept stays there after each of its edits lands in an `edit_note` of its own

#### Scenario: Another date or category is another statement

- **WHEN** an `add_observation` was refused for its kind and kept
- **AND** the same text lands with another kind and another `as_of` or another category
- **THEN** the kept row stays in `unsettled_writes`

#### Scenario: A target that takes one save still keeps what the refused one said

- **WHEN** a `create_entity`, the creation of a collection, a `supersede_note`, a correction of a Source or a recap of a named episode was refused and kept
- **AND** the same command to that target lands with another summary, text, purpose or decision
- **THEN** the kept row stays in `unsettled_writes`
- **AND** the same command with every value of the row supersedes it

### Requirement: A later new page may add to the refused one, but not bring its own content

A save that creates a page or a file SHALL also supersede a kept row when it holds every value of the row and adds arguments. It SHALL NOT supersede the row when an added argument is a text, passages, files or an adopted file.

#### Scenario: A corrected new page closes the refused one

- **WHEN** a new page is refused because its type needs a summary
- **AND** the same page with a summary lands
- **THEN** the refused save is no longer listed as failed
- **AND** a page of the same title with another text leaves it listed

#### Scenario: A later Source brings its own content

- **WHEN** a save of a link is refused, and a Source with the same title and link lands with a text, passages or a file of its own
- **THEN** the refused save stays listed

### Requirement: A corrected value still says what was refused

A kept row SHALL record the argument names from its refusal. At most one named value MAY change. It must be present and non-empty. A place, switch or whole object cannot change. A list keeps its length and order. A kept plain number, ISO date or run of letters may be corrected. Other text SHALL keep the same non-empty lines in order and may gain only a bullet, a label or link brackets on each line.

#### Scenario: A corrected status supersedes the kept edit

- **WHEN** an `edit_plan_item` that set a status that does not exist was refused and kept
- **AND** a later `edit_plan_item` to that item sets another status and the same other fields
- **THEN** the kept row is superseded and leaves `unsettled_writes`
- **AND** a later edit that removes the status leaves the row open

#### Scenario: One entry of a refused list is corrected

- **WHEN** an `add_observation` was refused for one of its two tags and kept
- **AND** the same text lands with that tag corrected
- **THEN** the kept row is superseded
- **AND** the same text with one tag, with both tags changed or with the tags in another order leaves it listed

#### Scenario: A text gains the markup that it lacked

- **WHEN** a `create_note` was refused because its text states no fact, or for a link that is not marked, and kept
- **AND** the same text with a bullet, a label or link brackets added lands under the same title
- **THEN** the kept row is superseded
- **AND** a text that lacks a line, or changes a word, a number, a relation name or a label of one, leaves the kept row listed

#### Scenario: A text is too long to compare by line

- **WHEN** a `create_note` was refused for a part of its text, and the kept or the later text has more than 100,000 characters
- **AND** the same text with that part corrected lands under the same title
- **THEN** the kept row stays in `unsettled_writes`
- **AND** a later save with an equal text and every other value of the row supersedes it

### Requirement: A corrected place closes its row only by the redeem

A place of a page edit is its old text, heading, row, unit or span. A later save with another place than the row SHALL NOT supersede it, also where the refusal was about the place. Such a refusal SHALL name as its next step the redeem with the corrected place, before what became of the input, and `kept` SHALL leave the place as a slot to fill. The redeem with the corrected place SHALL close the row when it commits.

#### Scenario: The same change in another place leaves the row listed

- **WHEN** an `edit_note` was refused because the page does not hold its old text or heading, and kept
- **AND** an `edit_note` that writes the same new text in another place of that page commits
- **THEN** the kept row stays in `unsettled_writes`

#### Scenario: An edit that lacks its place names the redeem

- **WHEN** an `edit_note` was refused because it names no old text, heading, row, unit or observation, and kept
- **AND** the same edit with some place commits as a new edit
- **THEN** the kept row stays in `unsettled_writes`
- **AND** the redeem in `kept` holds a slot for the place, and closes the row once it is filled and commits

#### Scenario: A redeem with the corrected place closes the row

- **WHEN** an `edit_note` or an `edit_observation` was refused because its page does not hold the old text, the heading, the row or the unit that it names
- **THEN** the reply says to fill the corrected place into the redeem in `kept` and to send that
- **AND** that redeem commits, and the kept row closes as applied

### Requirement: A later save replaces a kept file only with the same bytes

A kept row that holds files SHALL be superseded only by a save of the same bytes, whatever its tool: it stored them, or found all its files stored already. It SHALL also set the row's other arguments to the same values. The row SHALL then close as applied and release its files, unless "A kept save closes only with its whole input" keeps it.

#### Scenario: The same file in a new upload supersedes the kept row

- **WHEN** a `save_source` or a `save_evidence` with a file was kept
- **AND** the same save with the same bytes under a new upload commits
- **THEN** the kept row leaves `unsettled_writes`

#### Scenario: The same file without its transcription

- **WHEN** a `save_source` of a file with a transcription was kept
- **AND** a save of the same bytes under that title commits without the transcription
- **THEN** the kept row stays in `unsettled_writes` with its file

#### Scenario: The vault holds the kept files already

- **WHEN** a `save_source` or a `save_evidence` with files was kept, and the vault holds the bytes of every one of them
- **AND** the row is redeemed, or the same save is sent again
- **THEN** nothing is written, the reply says that the files are already saved, and the row leaves `unsettled_writes`
- **AND** while one of the files is not stored, the row stays with all its files

### Requirement: Only its bytes identify a kept file

A later save SHALL count as holding a kept file only by its bytes, never by its link, id or name. A row whose file was never fetched SHALL follow the rule for a row without files.

#### Scenario: Another file under the same title leaves the kept file listed

- **WHEN** a `save_source` with a file was kept
- **AND** a later `save_source` with the same title and another file commits, also where the same link served it
- **THEN** the kept row keeps its file and stays in `unsettled_writes` and the notice

### Requirement: A kept save closes only with its whole input

Every automatic closure SHALL use one check of the answer's omission marker and the operation's declaration. A full answer can prove the whole input, including input already present. A commit with no full answer can prove it only when the operation cannot omit input. Known omissions SHALL keep the row open. A save that changes nothing owes no reason. A redeem MAY replace caller-named values and unfetched attachments. It SHALL account for the rest and send every file whose bytes the row holds.

#### Scenario: A lost or shortened answer cannot prove that a save landed whole

- **WHEN** a kept save's operation can omit part of its input
- **AND** a later commit is known but its full reply is unavailable
- **THEN** a resend, a queued settlement, a sweep or a redeem keeps the row and its input

#### Scenario: An observation edit is already satisfied

- **WHEN** an identical resend of a kept edit confirms that all its input is already present
- **THEN** the row closes without a second write

#### Scenario: A redeem names a replacement for a kept value

- **WHEN** the caller names a replacement or removal in the redeem overrides
- **AND** the redeem lands whole and sends every kept file
- **THEN** the row may close without the values the caller replaced or removed

#### Scenario: The vault holds the file without its transcription or caption

- **WHEN** a `save_source` or a `save_evidence` with a file and a transcription, a caption or a reason was kept, and the vault holds the file on a page without it
- **AND** the row is redeemed, or the same save is sent again
- **THEN** the reply names what was not saved and says to put it in a note that cites that page
- **AND** the row stays with its input and its files, also where the same save stored another file

#### Scenario: A new page is saved without one of its relations

- **WHEN** a kept save creates a page, and its redeem or the same save sent again lands without a relation that needs a type
- **THEN** the reply names the relation that was left out, and the row stays with its input
- **AND** no later sweep closes the row

#### Scenario: The earlier page holds the same words

- **WHEN** the page of the stored file holds the same transcription, caption or reason as the kept save
- **THEN** a redeem or the same save sent again closes the row

#### Scenario: A text that is there already under another title

- **WHEN** a kept `save_source` holds a text that the vault holds already as a Source with another title
- **THEN** a redeem or the same save sent again writes nothing, names the title as not saved, and leaves the row with its input

#### Scenario: The same redeem again

- **WHEN** a redeem that found every file stored already is sent again
- **THEN** it gives the same answer and writes nothing

### Requirement: A save during the start-up warm-up queues without the check of its values

While a managed service still builds its inventory of private paths, a save that is about to queue SHALL queue at once. The checks before queueing that read the vault SHALL NOT run, because they would wait for that build and could count a page as missing that they cannot prove. The save's replay gives any refusal, and a refused save ends `failed` with its arguments.

#### Scenario: An edit is sent while the inventory is still being built

- **WHEN** the agent edits a page by its file path right after the service started
- **THEN** the reply says that the edit is queued, without a wait for the inventory
- **AND** the edit is applied once the inventory is ready

### Requirement: A redeem sends every kept file before its row closes

A redeem SHALL have sent every file that the row keeps before the row closes, whether or not it wrote something. A kept file counts as sent under its own handle or as a new upload of the same bytes. A file that an adoption does not select is not sent. A file that the kept call's own adoption did not select is not counted.

#### Scenario: A redeem that sends fewer files than the row keeps

- **WHEN** the agent redeems a kept save of two files with only one of them, and the vault holds that one already
- **THEN** nothing is written and the row stays with both files

#### Scenario: A redeem that stores one file and leaves another out

- **WHEN** the agent redeems a kept save of two new files, which can answer from an earlier copy, with only one of them, or with an adoption that selects one
- **THEN** that file is saved and the row stays with both files
- **AND** the reply says to redeem the save again with its whole file list, or to leave the row where the file is not wanted

#### Scenario: A redeem that left out a file loses its reply

- **WHEN** a redeem of a save that can answer from an earlier copy puts a text in place of a kept file, commits and loses its reply
- **THEN** the row stays with its file, and the reply says to redeem the save again with its whole file list
- **AND** the same redeem again does not save the text a second time

#### Scenario: A redeem of an owner-only Source leaves out a file

- **WHEN** a redeem of an owner-only Source without an adoption key or import ID stores one of its two files
- **THEN** the row stays, and the reply says to check which files are saved, to redeem with `files` that name only the missing ones, and then to dismiss the kept save
- **AND** where the memory takes no dismissal yet, it says to leave the kept save as it is
- **AND** an agent that follows the reply stores no file twice

#### Scenario: A redeem of an owner-only Source dies without a reply

- **WHEN** the process of a redeem of an owner-only Source file dies after its commit, and the claim holds no reply
- **THEN** the sweep closes the row where the redeem had no overrides
- **AND** with overrides the row stays, because nothing shows that the redeem sent every file

#### Scenario: A file that was never fetched is left out

- **WHEN** the agent redeems a kept save of two files that were never fetched with only one of them, also where the redeem's process dies after its commit
- **THEN** the row stays with its input

### Requirement: A reply that cannot say what was left out keeps the row

For a save that can answer from an earlier copy, a reply that cannot say whether something was left out, because it was lost, was shortened or rests on a page that was not compared, does not count as reporting none, so the row SHALL stay. A save without files that wrote its text left nothing out.

#### Scenario: A queued save answers with less than its whole reply

- **WHEN** a save that can answer from an earlier copy was kept, the same save then landed through the queue, and it is sent again
- **AND** the answer is a shortened outcome, or names only the receipt
- **THEN** the kept row stays with its input, unless the answer shows that every file was new

### Requirement: A save that never answers from an earlier copy closes its row without a reply

A correction and an owner-only Source without an adoption key or import ID need no reply, so their proven commit SHALL close the row after a redeem that sent every file, or after a resend where the row holds no file. A note never does either, so its shortened answer SHALL close its row.

#### Scenario: The reply of an owner-only Source file was lost

- **WHEN** a kept owner-only Source of a file, without an adoption key or import ID, is redeemed, or sent again where the row holds no file, commits and loses its reply
- **THEN** the row closes as applied, and no second page or copy is written

### Requirement: A redeem after a lost reply runs under a key of its own

After a redeem that sent files lost its reply, and its save can answer from an earlier copy, the next redeem of the row SHALL run under a key of its own, also with the same overrides. Under the first key it would read a claim that holds no reply either.

#### Scenario: The reply of a file redeem was lost

- **WHEN** a redeem that sent files, of a save that can answer from an earlier copy, commits and its reply is lost
- **THEN** the row stays with its input and its files, and the reply says to redeem it again
- **AND** that redeem runs under a key of its own, finds the files stored, and names what the vault lacks or closes the row

### Requirement: The whole input of a kept save is its files, texts and fields

A setting of the capture that no page keeps, such as speaker labels, SHALL NOT be compared. A file's name SHALL NOT count. A queued save writes no kept row of its own; its receipt settles as "The same receipt resolves to one terminal outcome" says.

#### Scenario: The stored file has another name

- **WHEN** a kept file is redeemed and the vault holds its bytes, words and fields under another file name
- **THEN** the row closes as applied

### Requirement: A page is found by every name

A save that names a page, or a statement of one, SHALL also match a kept row by the page's path, where the keep read it.

#### Scenario: A page edit under another name of the page supersedes the kept row

- **WHEN** an `edit_note` that names its page by title was kept
- **AND** the same edit under the page's path or current id commits
- **THEN** the kept row is superseded and leaves `unsettled_writes`
- **AND** an edit, a removal or a replacement of a statement on that page does the same

### Requirement: Target keys come from results and arguments

A Records save's target key SHALL be the result's collection id with its item key. Another operation's target key SHALL come from its declared target fields. A kept or queued row's target key SHALL be computed from its arguments when the row is written. When the item key cannot be derived, the row SHALL keep only its target collection. A successful save SHALL write to the intake only on a match. A process with no intake store SHALL make no intake lookup.

#### Scenario: A kept row without a target key is not superseded

- **WHEN** a kept row's arguments give no target key
- **THEN** only a redeem or a dismissal closes it

#### Scenario: A save on a machine with no intake store makes no lookup

- **WHEN** a CLI save commits on a vault that has no intake store
- **THEN** the save opens no intake database

### Requirement: An add refused before its collection existed is found by its title and natural key

An add refused before its collection existed SHALL take as its target the title and the values of the natural key it declares. An add with another natural-key value SHALL NOT supersede it. With no such key it has no target. An add that names a collection which does not exist SHALL be found by exactly that name and its whole item. A recap that names no episode SHALL take its subject as its target.

#### Scenario: Another first row leaves the refused one listed

- **WHEN** an `add_record` with `new_collection` was refused and kept
- **AND** an add with the same title and another natural-key value starts the collection
- **THEN** the kept row stays in `unsettled_writes`
- **AND** an add with the same natural-key values that sets all its fields to the same values supersedes it

#### Scenario: An add to a list that does not exist yet

- **WHEN** an `add_plan_item` or an `add_record` was refused because its collection does not exist, and kept
- **AND** the same item lands under the same collection name once that collection exists
- **THEN** the kept row is superseded
- **AND** another item, or the same item in a collection of another name, leaves it listed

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

A busy file capture that answers `committed: null` SHALL keep a row that records each file's state: a stored file with its stored reference, an unstored file with its pinned handle. Its reply SHALL lead with "Partly saved: N of M files are saved." and say the other files are kept, with the reference in `kept`, not in the text. A redeem SHALL send only the unstored files, because a held file that was stored cannot be claimed again.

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

#### Scenario: Kept rows do not block the drainer's queue

- **WHEN** a scope has reached its kept caps and early receipts mode is on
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

The kept write SHALL have its own bound within the write budget. A refusal other than busy that a caller awaits SHALL have a bound of 5 s instead. A miss SHALL reply `kept: unavailable` with "Evermatter could not keep your input this time", and the service SHALL count the miss and alert. Under load, misses SHALL stay under 0.1% of refused covered saves. A vault's first refused save SHALL create its intake store before that bound, waiting for a lock no longer than a busy answer's bound.

#### Scenario: A kept write that misses its bound says so

- **WHEN** the intake cannot take the kept write within its bound
- **THEN** the reply carries `kept: unavailable` and the refusal
- **AND** the service counts the miss

#### Scenario: A refused save outlasts a short hold of the intake

- **WHEN** a save is refused for its content while another writer holds the intake for longer than the bound of a busy answer
- **AND** the intake is free again within 5 s
- **THEN** the whole input is kept, once, and the reply carries its reference

#### Scenario: A vault's first refused save creates the store before the bound starts

- **WHEN** a vault has no intake store and a covered save is refused
- **THEN** the call first creates the store, waiting for another process's lock no longer than the kept-write bound, and its writes may take up to the store timeout
- **AND** the kept write then has its own bound, and once creation succeeds, a later refused save of that vault waits for no store creation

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

### Requirement: Every owner reply carries a save notice

An owner command's reply object from the serving process SHALL carry `save_notice` for unresolved saves, a full kept cap or unreadable counts. Closed schemas, MCP replies with a separate text projection, authorization refusals before dispatch and exact receipt replies SHALL retain their wire shape. The notice SHALL count unknown outcomes apart from failed ones, record no delivery and name a save only as `name-every-failed-save` says. Delegated sessions, stdio, CLI and disabled Cloud get none.

#### Scenario: A read carries the notice

- **WHEN** a login's save failed after its call answered "Not confirmed yet"
- **AND** the login has a connector restriction
- **THEN** that login's next `search_memory` reply carries "1 save failed; see review."
- **AND** the notice names no title, reference or argument

#### Scenario: Saves not confirmed are counted apart

- **WHEN** a scope holds two failed rows and one row marked outcome unknown
- **THEN** each eligible owner reply carries "2 saves failed, 1 save not confirmed; see review."

#### Scenario: A reply that does not arrive loses no notice

- **WHEN** a reply that carries the notice times out before it reaches the caller
- **THEN** the caller's next reply carries the same notice

#### Scenario: Failed rows from an earlier release count

- **WHEN** a scope holds three failed rows written by an earlier release
- **THEN** each eligible owner reply carries "3 saves failed; see review." until the owner dismisses them

### Requirement: Notice counts stay current without slowing a reply

The intake store's triggers SHALL update notice count rows in the transaction that changes a save. The serving process SHALL cache each caller's counts and refresh them when `PRAGMA data_version` changes or the read connection reopens. A refresh SHALL run under a bound of its own: point reads and a kept-cap-bounded read of grace deadlines. A reply SHALL wait at most 10 ms to ask for a refresh and at most 50 ms for one that starts after it asked, and otherwise use the last counts.

#### Scenario: A failure in the serving process is on the next reply

- **WHEN** the serving process's drainer settles an open receipt as failed after its call answered "Not confirmed yet"
- **THEN** the sending login's next reply carries the notice for it

#### Scenario: A dismissal from the CLI clears the notice

- **WHEN** a scope's only failed row is dismissed with `evermatter intake dismiss <ref>` while the service runs
- **THEN** the service's next owner reply carries no notice

#### Scenario: A kept row enters the notice when its grace ends

- **WHEN** a refused save's reply named its kept reference
- **AND** its 600 s grace passes with no other intake change
- **THEN** the next owner reply carries "1 save failed; see review."

#### Scenario: A failed read is retried

- **WHEN** a count read fails
- **THEN** the counter retries it after 1 s, then at doubling intervals of at most 30 s
- **AND** replies keep the last nonempty notice until 60 s pass with no successful read

#### Scenario: A count that could not be read is visible

- **WHEN** no current counts are available and no recent nonempty notice can be reused
- **THEN** the notice says that Evermatter could not check for failed saves

#### Scenario: The notice adds no query when nothing changed

- **WHEN** no intake row changed since the counts were read
- **THEN** a read that carries the notice runs no intake query beyond the change check

### Requirement: A Cloud cell keeps inputs while the person's parts wait for the gateway

A Cloud cell SHALL keep refused saves, redeem them through their reference and supersede them, within the scope and cell caps. It SHALL give a busy save the answer budget and the busy refusal. One Cloud switch SHALL hold the notice, the snapshot checks before the save runs, and preparing, settling and dismissing, off until the gateway confirmation assertion exists. While off, no Cloud reply SHALL promise settlement in Cloud Home or name a local command.

#### Scenario: A refusal on a Cloud cell is kept and redeemable

- **WHEN** a Cloud cell refuses a covered save because one value has the wrong type
- **THEN** the reply names the kept reference and the complete `review.redeem_save` call
- **AND** a redeem with the corrected value commits once

#### Scenario: A corrected save on a Cloud cell supersedes the kept row

- **WHEN** a Cloud login's save was kept
- **AND** a later save of that login that supersedes it under the rules above commits
- **THEN** the kept row leaves `unsettled_writes`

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

## RENAMED Requirements

- FROM: `### Requirement: The declared value refusal holds nothing and names the resend`
- TO: `### Requirement: The declared value refusal keeps the save and names the redeem`

## MODIFIED Requirements

### Requirement: An accepted save has a durable receipt before dispatch

The service SHALL persist a covered save and its resume inputs before it reports the save accepted. With the synchronous answer on, an interactive save answers within the budget instead. Heavy work and early receipts mode SHALL return a pollable reference. A Source batch file SHALL stay outside acceptance until the service can retain it. For a save reported accepted, a refusal that reads vault state SHALL come from the replay, except the declared value refusal and the snapshot checks.

#### Scenario: The store cannot take an interactive write

- **WHEN** the synchronous answer is on, the collection store is occupied and an interactive covered save passes admission
- **THEN** the call answers applied, refused or busy within the answer budget
- **AND** the intake holds no queued row for it

#### Scenario: The store cannot take heavy work

- **WHEN** the collection store is occupied and the save is explicit heavy work, or early receipts mode is on
- **THEN** the service returns its accepted reference without waiting for the store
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

Every recall reply, and every reply to a save the intake admits, to an owner caller with unsettled saves SHALL carry an `unsettled_writes` block, read within 500 ms. It SHALL list the caller's open receipts, queued saves, failed saves and `kept` rows past their grace, each with its reference and title or tool, led by one sentence the agent can repeat to the user. A save SHALL leave it only when applied, superseded, settled or dismissed. The service SHALL record no delivery.

A recall's `user_summary` SHALL say nothing of a `kept` row, because an agent repeats that field as it stands and any conversation of the registration recalls. The block's own summary names the row.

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

#### Scenario: Another conversation recalls beside a refused save

- **WHEN** a login's kept row is past its grace, and a conversation that did not send it recalls
- **THEN** the reply's `user_summary` says nothing of that row
- **AND** `unsettled_writes` names it, and says that the conversation that sent it tells the person and another one leaves it out of an answer about something else

#### Scenario: Many unsettled saves stay bounded

- **WHEN** a login has more unsettled saves than the block lists
- **THEN** the block lists the bounded number and gives the totals of queued, failed and kept saves

#### Scenario: An unreadable intake is not reported as settled

- **WHEN** the intake store cannot be read within 500 ms during a recall or a save, or the issuer cannot confirm the login of a caller with unsettled saves
- **THEN** the reply marks `unsettled_writes` unknown instead of omitting it
- **AND** it names no save

#### Scenario: Replays and delegated sessions do not see the block

- **WHEN** the drainer replays a queued save, or a delegated session of the owner recalls or saves
- **THEN** that reply carries no `unsettled_writes` block and changes nothing that a later reply shows

### Requirement: The unsettled block names how to clear a failed save

Each `unsettled_writes` entry SHALL say how it clears. A `kept` row, or a `failed` one with `committed: false` or that a redeem left incomplete, SHALL name its `review.redeem_save` call, leaving a key-only edit's row id to fill, or with no arguments ask for one resend. An outcome-unknown row SHALL ask for a landing check, then settlement. A personal install SHALL name `evermatter intake dismiss <ref>`. A Cloud cell SHALL name no local command and, with its switch off, ask for the check alone.

#### Scenario: A login with a failed save learns how it is cleared

- **WHEN** a login's queued edit has failed with `committed: false` on a personal install
- **THEN** that login's replies name the `review.redeem_save` call for it
- **AND** they name `evermatter intake dismiss <ref>` on the machine that hosts the vault

#### Scenario: A kept save that a redeem left incomplete names its redeem call

- **WHEN** a redeem stored one file of a kept save and left out another
- **THEN** that login's replies name the `review.redeem_save` call for the row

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

Before accepting a save, the serving process SHALL apply its argument checks: compact observation metadata, an episode recap's own validation, and the argument rules of `record_memory` and `plan_memory`. A refused save SHALL get that refusal at once and be kept, not queued, even when the egress filter faults. Vault-state refusals SHALL stay at the replay, except those that other requirements here define and the snapshot checks, on a Cloud cell once its switch is on.

#### Scenario: An oversized recap behind the queue is refused at once

- **WHEN** an owner sends an `episode_memory` record whose decided item exceeds its size cap
- **AND** earlier saves are still queued
- **THEN** the call returns `EPISODE_TOO_LARGE` with a kept reference
- **AND** the intake queues only the earlier saves and keeps the refused recap as a `kept` row

#### Scenario: An edit of a page that a queued save creates still queues

- **WHEN** the synchronous answer is off, or the save is heavy work, or early receipts mode is on
- **AND** an owner sends an edit of a page that a queued save will create, and that save has not been applied yet
- **THEN** the edit is queued behind it, not refused for the missing page

#### Scenario: With the synchronous answer on, an edit of a page that an in-flight save creates runs on its own

- **WHEN** the synchronous answer is on and an interactive save that will create a page is still in flight
- **AND** an owner sends an interactive edit of that page
- **THEN** the edit runs and, while the page is absent, gets its own missing-page refusal with its input kept

#### Scenario: An argument refusal comes back when the egress filter faults

- **WHEN** an owner sends a `record_memory` call whose arguments its action refuses
- **AND** earlier saves are still queued
- **AND** the terminal egress filter faults
- **THEN** the call returns that refusal
- **AND** the intake queues only the earlier saves and keeps the refused call as a `kept` row

### Requirement: A Records value its declared fields refuse is refused before queueing

Before a `record_memory` append or update, except during start-up warm-up, values SHALL be checked against declared types, formats, enums and nested rules. The save SHALL be refused and kept only if the route is open and the writer would refuse that value first. In a store collection, an unrelated open save SHALL NOT hide a refusal the declaration decides. An edit refused for its row SHALL go to the writer behind any open or new save. Unknown and required fields SHALL follow the snapshot checks.

#### Scenario: An undeclared Records value behind the queue is refused at once

- **WHEN** an owner sends a `record_memory` append whose value lies outside a field's declared enum
- **AND** the normal route is open and the writer would refuse that value first
- **AND** earlier saves are still queued
- **AND** there is no open queued save of a command that declares `sets_any_frontmatter_field`, and no open `record_memory` or `plan_memory` save carrying `manifest_text`
- **THEN** the call returns `SCHEMA_ENUM` with a kept reference
- **AND** the intake queues only the earlier saves and keeps the refused call as a `kept` row

#### Scenario: A stale Records edit keeps its guard refusal

- **WHEN** an owner sends a busy `record_memory` update with an undeclared value and a stale row or container guard
- **THEN** the update is left to the writer
- **AND** the writer returns the same stale guard refusal as a direct update

#### Scenario: An unrelated open save does not hide an undeclared value

- **WHEN** an owner sends a busy `record_memory` update with current guards and a value that the declaration refuses for any row
- **AND** an open save adds another row to that collection
- **THEN** the update gets that refusal at once with a kept reference

#### Scenario: An earlier save can change the guards of a Records edit

- **WHEN** an owner sends a busy `record_memory` update that the writer would refuse first for its row or container guard
- **AND** another save is open at the queue mark or enters the intake during the value check
- **THEN** the update is left to the writer, which checks its guards after the earlier save

### Requirement: A Planning value that the vault does not define is refused before queueing

For store-owned Planning saves, the intake SHALL check supplied values, including an add's explicit null, against Planning and field rules. For file-backed adds that enter the queue path, the intake SHALL check Planning values and the missing-parent rule. It SHALL refuse only if the normal route is open, this is the writer's first refusal, and the required reads succeed within the intake budget. Otherwise it SHALL leave the save to the writer.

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
- **THEN** the save is left to the route's own refusal at the writer without disclosing the collection's enum values

#### Scenario: A read-only Cloud cell refuses a save with a backlog

- **WHEN** a Cloud cell is in read-only mode, the store is busy and an earlier save is queued
- **AND** an owner sends a Planning save with an undeclared value
- **THEN** the ordinary dispatcher refuses the write with `CLOUD_CELL_READ_ONLY`
- **AND** the intake holds only the earlier save and discloses no allowed values

#### Scenario: A busy file-backed add with an invalid Planning value is refused at once

- **WHEN** an owner sends a `plan_memory` add with a priority or horizon absent from the vault's Planning values
- **AND** the file-backed collection's save route is open and the writer would refuse those values first
- **AND** the add enters the queue path and earlier saves cannot change the declaration
- **THEN** the call returns the same Planning refusal as a direct add without adding a queued save

#### Scenario: A busy file-backed add missing a required parent is refused at once

- **WHEN** an owner's add of an active committed item without a parent or area enters the file-backed queue path
- **AND** its kind requires a parent and the bounded check confirms the same first refusal as a direct add
- **AND** earlier saves are queued and cannot change the declaration
- **THEN** the call returns the same relationship refusal as a direct add without adding a queued save

#### Scenario: A busy add to a file collection is queued

- **WHEN** the synchronous answer is off, or the save is heavy work, or early receipts mode is on
- **AND** an owner sends a `plan_memory` add with an undeclared value for a collection-specific enum to a file-backed collection
- **AND** earlier saves are still queued
- **THEN** the save is queued
- **AND** its replay gives the same refusal as a direct add

#### Scenario: A busy add to a file collection is left to the writer

- **WHEN** the synchronous answer is on and an interactive `plan_memory` add with an undeclared enum value goes to a file-backed collection
- **THEN** the save is left to the writer
- **AND** the writer gives the same refusal as a direct add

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

### Requirement: The same receipt resolves to one terminal outcome

The service SHALL settle each accepted reference as committed or failed with a reason, treat unsettled commit evidence as unknown and never replay it automatically, and verify current authority at lookup and before application. A matching resend within the retry window SHALL return the same reference, including when it failed. A busy refusal SHALL hold no retained outcome. A save whose reply names rows or files it did not apply SHALL settle failed with its arguments kept.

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

#### Scenario: A busy refusal holds no retained outcome

- **WHEN** a covered MCP save answered busy
- **AND** the owner sends the identical call within the retry window
- **THEN** the call runs as a new call, and no retained outcome answers it

### Requirement: Queued saves land once, in arrival order

One drainer in the serving process SHALL apply queued saves in acceptance order, through the ordinary dispatcher, as the principal that sent each save. A contention refusal during application SHALL leave the save queued and retried until the head wait ends it. While the synchronous answer is off, or for heavy work or early receipts mode, a new eligible save that arrives while saves are queued SHALL queue behind them at once. A save that the resend rule queues again SHALL queue at the tail.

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

- **WHEN** the synchronous answer is off and saves are queued and not yet applied
- **AND** the owner sends another eligible save
- **THEN** the call returns its queued receipt without waiting the intake wait
- **AND** the save is applied after the earlier ones

### Requirement: A busy save is accepted durably instead of refused

While the synchronous answer is off, and for explicit heavy work and early receipts mode, the serving HTTP process SHALL accept a save durably when the vault mutation boundary stays busy, instead of returning `MUTATION_BUSY`. Acceptance SHALL persist the save to a machine-local store that survives a process kill and a power loss before the receipt is returned. An eligible save SHALL wait for the boundary for at most the intake wait (2 s by default) before it is accepted.

#### Scenario: A save during a long hold comes back queued

- **WHEN** the synchronous answer is off and a long writer holds the boundary
- **AND** the owner sends an `observe_memory` save through MCP
- **THEN** within about the intake wait the call returns `success: true`, `state: "queued"`, `committed: false`, and a `queued_write.ref` of the form `exomem://queued-write/<id>`
- **AND** `user_summary` starts with "Queued, not saved yet"
- **AND** the reply names no page title or id

#### Scenario: A save during start-up comes back queued

- **WHEN** the synchronous answer is off, and the serving process has just started, or taken over after an upgrade, and still waits for retrieval to be ready
- **AND** the owner sends an eligible save that meets a busy boundary
- **THEN** the save is queued as during a long hold, because the drainer starts before the start-up waits

#### Scenario: With the answer on, an interactive save is not accepted

- **WHEN** the synchronous answer is on and a long writer holds the boundary
- **AND** the owner sends an `observe_memory` save through MCP
- **THEN** within W plus the kept-write bound, plus the store's creation on the vault's first refused save the call answers busy with its input kept
- **AND** the reply carries no `queued_write.ref`
