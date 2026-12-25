## ADDED Requirements

### Requirement: A Store-Mode Save Occupies The Store Thread Only For Its Commit Unit

In a store-mode vault, a governed save that has a validity stamp and whose command declares a commit unit SHALL run its preflight on the request worker and only the commit unit on the collection store thread. The unit SHALL hold the boundary, the stamp check, source closure, the commit transaction, the generation bump and the outcome record. Routing, reads, the corpus context, contract evaluation and advice MUST NOT run on the store thread.

#### Scenario: A slow preflight does not delay another save

- **WHEN** one save's preflight takes several seconds
- **THEN** another save's commit unit runs on the store thread without waiting for it
- **AND** a read at the last commit completes without waiting for it

#### Scenario: The commit unit holds one transaction

- **WHEN** a save's commit unit runs
- **THEN** page bytes, audit rows, projection intents and derivation intents commit in one transaction
- **AND** the save's reply follows that transaction and its outcome record

### Requirement: A Save's Preflight Reads One Revision And Never Writes

A save's preflight SHALL read every input from one store revision, through a snapshot that refuses store writes, and SHALL release its store checkout once the snapshot opens. A store write that a preflight attempts MUST fail with an error. A preflight MUST NOT run on the store thread when no writer is open. It SHALL open the writer first, then prepare.

#### Scenario: A commit lands between two reads of one preflight

- **WHEN** another save commits after a preflight read a page and before it reads that page's relationships
- **THEN** both reads answer at the revision the preflight began with

#### Scenario: A preflight attempts a store write

- **WHEN** code in a preflight attempts a store write
- **THEN** the attempt fails with an error and nothing commits

#### Scenario: No writer is open

- **WHEN** a save arrives while the store has no open writer
- **THEN** the writer opens before the preflight reads
- **AND** the preflight does not run on the store thread

#### Scenario: A long preflight leaves the checkout free

- **WHEN** a preflight runs for several seconds
- **THEN** it holds a read snapshot and no store checkout
- **AND** other requests still get a checkout

### Requirement: A Preflight Pins A Revision That Derivation Has Reached

A preflight SHALL pin its revision R only when derivation holds no work at or below R, because unit-reference checks read derived links. It SHALL wait for derivation within a share of the answer budget and hold no store connection while it waits. When derivation is still behind at the end of that wait, the save SHALL answer the retryable `COLLECTION_STORE_BUSY` with `committed: false` and keep its input.

#### Scenario: Derivation is behind at the first look

- **WHEN** a save arrives while derivation holds work for an earlier commit
- **THEN** the preflight waits and pins R once that work is derived
- **AND** its unit-reference checks read links that are current at R

#### Scenario: Derivation stays behind

- **WHEN** derivation is still behind when the wait ends
- **THEN** the save answers `COLLECTION_STORE_BUSY` with `committed: false`
- **AND** the caller's input is kept

### Requirement: A Stale Validity Stamp Returns The Save To Its Worker

When the validity stamp is stale at the commit unit, the unit SHALL NOT revalidate. It SHALL return the save to its worker, which revalidates against the current store state and resubmits until the save's answer budget runs out. The save SHALL then answer the retryable `COLLECTION_STORE_BASIS_MOVED` with `committed: false` and keep its input.

#### Scenario: Another save commits after the preflight

- **WHEN** another save commits a different page after this save's preflight
- **THEN** the commit unit hands the save back without validating again
- **AND** the worker revalidates and the save commits once

#### Scenario: The stamp keeps going stale until the budget ends

- **WHEN** every resubmission finds the stamp stale and the answer budget runs out
- **THEN** the save answers `COLLECTION_STORE_BASIS_MOVED` with `committed: false`
- **AND** the caller's input is kept and nothing committed

#### Scenario: A stale page is still refused inside the transaction

- **WHEN** a page's stored bytes at commit differ from the bytes the preflight read
- **THEN** the per-page path guard refuses the save with `STALE_SEMANTIC_WRITE` inside the commit transaction
- **AND** nothing commits

#### Scenario: A conflicting save keeps its refusal

- **WHEN** two saves target the same title or the same page
- **THEN** the second save receives the refusal it receives today

### Requirement: A Save Without A Validity Stamp Runs Whole

A save that has no validity stamp SHALL run its whole leaf on the store thread, as a leaf without the flag does. A caller known to be restricted SHALL take that path up front. The commit unit MUST NOT hand such a save back for a moved revision, because no later check can make it current. A stamp is absent for a restricted caller, unmatched status dependencies or a stale definitions witness.

#### Scenario: A restricted caller saves

- **WHEN** a restricted caller saves a page
- **THEN** the save runs its whole leaf on the store thread without a preflight on the worker
- **AND** it never answers `COLLECTION_STORE_BASIS_MOVED`

#### Scenario: The witness goes stale during the preflight

- **WHEN** the definitions witness is stale when the preflight ends
- **THEN** the save runs its whole leaf and does not return to its worker

### Requirement: A Leaf Declares Whether Its Save Splits

A write leaf SHALL declare, as a flag on its command, that it supplies its commit as a unit that can run alone on the store thread. A leaf with the flag runs split. Any other leaf runs whole on the store thread. The choice MUST NOT depend on a list of command names.

#### Scenario: A leaf with the flag runs split

- **WHEN** a command whose declaration carries the flag saves in a store-mode vault
- **THEN** only its commit unit runs on the store thread

#### Scenario: A leaf without the flag is unchanged

- **WHEN** a command without the flag saves in a store-mode vault
- **THEN** it runs whole on the store thread, as before

#### Scenario: A new command joins without a code list

- **WHEN** a new command declares the flag
- **THEN** it runs split without any change to the writer lease

### Requirement: A Store-Mode Write's Reply Is Built On The Request Worker

Only a store-mode write's leaf SHALL run on the store thread. The worker SHALL run the terminal egress filter, the disclosure receipt and the advice blocks in a served snapshot bound as the writer, so each decision matches the store-thread path. Where no snapshot can open, the filter SHALL run on the store thread, and no reply MAY leave unfiltered. The reply's content MUST NOT change, except in the cases of "A Committed Save Never Answers Busy Because Its Filter Cannot Run".

#### Scenario: A slow terminal filter does not hold the store thread

- **WHEN** the terminal egress filter of a committed save takes several seconds
- **THEN** another save's leaf runs on the store thread meanwhile

#### Scenario: A restricted caller gets the same filtered reply

- **WHEN** a restricted caller saves a page
- **THEN** the reply holds the content that the terminal filter allowed before this change

#### Scenario: The filter falls back to the store thread

- **WHEN** a committed save's snapshot cannot open, in a store handoff, a publication, a bootstrap or after an idle release
- **THEN** the filter runs on the store thread and the reply holds the same content

#### Scenario: A slow filter is not cut

- **WHEN** the filter of a committed save runs longer than the snapshot-open allowance after its snapshot opened
- **THEN** it finishes inside the snapshot, without a fallback and without a cut reply

#### Scenario: The owner gets the same reply

- **WHEN** the owner saves a store-owned page or a Records item
- **THEN** the reply holds what the store-thread path returned for the owner

#### Scenario: A replay is read in the leaf and filtered on the worker

- **WHEN** a keyed save is replayed
- **THEN** the leaf reads the stored result on the store thread
- **AND** the stored result passes the terminal filter on the worker and the reply is unchanged

### Requirement: Advice Runs Off The Store Thread And Cannot Change A Committed Outcome

After a save commits, its advisory steps SHALL run on the request worker, outside the store-thread call, and none SHALL change the committed outcome. Each advice block SHALL pass the same terminal egress filter as the rest of the reply, and a replay SHALL return the advice stored with the outcome. A step that writes advice state SHALL run under its own review-state lock and MUST NOT be skipped because the store is busy. A vocabulary advice step SHALL probe the boundary once and never wait.

#### Scenario: Slow advice does not hold the store thread

- **WHEN** a committed save's advice takes several seconds
- **THEN** another save runs on the store thread meanwhile

#### Scenario: Advice fails after the commit

- **WHEN** an advisory step fails after its save committed
- **THEN** the save's committed outcome is unchanged

#### Scenario: A writing step runs while the store is busy

- **WHEN** a step that writes advice state runs while the store thread is busy
- **THEN** it still runs under its own review-state lock
- **AND** the save's committed outcome is unchanged

#### Scenario: A restricted caller receives filtered advice

- **WHEN** a restricted caller saves and an advice block names an item hidden from that caller
- **THEN** the filter removes that item from the reply

#### Scenario: The owner receives the advice of the store-thread path

- **WHEN** the owner saves into a store-owned page or a Records item
- **THEN** each advice block decides release as the store-thread path did, in the served snapshot bound as the writer

#### Scenario: A restricted caller's due-state counts

- **WHEN** a restricted caller saves and a due item is hidden from that caller
- **THEN** the due-state counts in the reply exclude that item
- **AND** the due-state delta was applied outside the snapshot and not skipped

#### Scenario: A replay returns the same advice

- **WHEN** a keyed save is replayed after its first reply carried advice
- **THEN** the replay returns the same advice

### Requirement: A Committed Save Never Answers Busy Because Its Filter Cannot Run

When the terminal filter of a committed store-mode save cannot run, the reply SHALL be the committed outcome cut down to `committed: true`, the request id or idempotency key, and a withheld mark with a reason. It SHALL carry a result reference only where fast acknowledgement issued one, and MUST NOT carry a page path. It MUST NOT answer busy with `committed: false`, because an unkeyed retry would duplicate the save. The stored outcome SHALL carry the same mark.

#### Scenario: The store is disabled by a rollback

- **WHEN** a save commits and a rollback then disables the store before its filter runs
- **THEN** the reply holds `committed: true`, the request id or idempotency key and a withheld mark with its reason, and nothing else of the result

#### Scenario: The store is closed

- **WHEN** a save commits and the store closes before its filter runs
- **THEN** the reply holds `committed: true`, the request id or idempotency key and a withheld mark with its reason, and nothing else of the result

#### Scenario: The queued read misses its deadline

- **WHEN** a committed save's filter queues on the store thread and the read misses its deadline
- **THEN** the reply holds `committed: true`, the request id or idempotency key and a withheld mark with its reason
- **AND** the save is not answered busy

#### Scenario: The filter fails

- **WHEN** a save commits and its filter raises, in the snapshot or on the store thread
- **THEN** the reply holds `committed: true`, the request id or idempotency key and a withheld mark with reason `terminal_filter_failed`
- **AND** the save is not answered busy

#### Scenario: A result reference only where one was issued

- **WHEN** a cut reply answers a save for which fast acknowledgement issued no result reference
- **THEN** the reply carries no result reference and no page path

#### Scenario: A replay after a cut reply

- **WHEN** a keyed save is replayed after its reply was cut
- **THEN** the stored outcome shows the withheld mark and its reason
- **AND** the replay returns the stored result through the filter, or the cut reply with its mark again if the filter still cannot run
- **AND** its advice is `sync: unavailable` with the withheld reason, unless advice was attached since

#### Scenario: A save that committed nothing cannot release its reply

- **WHEN** a save's outcome states that it committed nothing and the store cannot release its reply
- **THEN** the save answers the retryable `COLLECTION_STORE_BUSY` with `committed: false`, the request id and the withheld mark
- **AND** a save whose leaf wrote nothing keeps no input, because a resend of it writes nothing

### Requirement: Advice That Cannot Run Is Marked, Never Dropped

Where no writer is admitted, an advice step SHALL run on the store thread, as the terminal filter does. If it still cannot run, the reply and the stored outcome SHALL mark the advice `sync: unavailable` with a reason, and a replay MUST return that mark and never present the omission as the whole advice. Review-state steps and the capture-sweep ledger need no snapshot and SHALL run regardless; the due-state deltas SHALL be queued regardless.

#### Scenario: No writer is admitted

- **WHEN** a committed save's advice finds no admitted writer
- **THEN** the advice runs on the store thread and the reply carries it

#### Scenario: The advice cannot run at all

- **WHEN** the store thread refuses the advice as well
- **THEN** the reply and the stored outcome carry `sync: unavailable` with a reason
- **AND** the save's committed outcome is unchanged

#### Scenario: A replay returns the mark

- **WHEN** a keyed save is replayed after its advice was marked unavailable
- **THEN** the replay returns the same mark, not an empty advice

#### Scenario: Review state is recorded without a snapshot

- **WHEN** no snapshot can open for a committed save
- **THEN** the steps that record review state still run under their own review-state lock
- **AND** the capture-sweep ledger record still runs
- **AND** the due-state delta and the observation delta are still appended to the projection queue
- **AND** they apply when the drainer's snapshot opens, and the save's due block meanwhile carries the `projection_behind` mark

### Requirement: Records Routing Reads The Committed Revision And Decides Release As Before

Records routing for a save's advice SHALL run on the request worker, in the served snapshot bound as the writer and opened after the commit, so that it sees the saved page. It SHALL decide release as the store-thread path does. Its data source SHALL be the maintained claims projection, not a reread of every Records collection per save. A caller MUST NOT see an item that an ordinary Records read hides from it.

#### Scenario: Routing sees the page just saved

- **WHEN** a save of a page into a Records collection commits
- **THEN** its routing advice is computed from a read context that includes that page

#### Scenario: A restricted caller saves

- **WHEN** a restricted caller saves and a Records item is hidden from that caller
- **THEN** the routing advice names nothing from that item

#### Scenario: No projection exists

- **WHEN** the claims projection is absent
- **THEN** routing advice is empty and the save's committed outcome is unchanged

### Requirement: Due-State Deltas Apply Off The Store Thread In Commit Order

With `EXOMEM_STORE_WRITE_WORKER` on, the store thread SHALL append each due-state delta to a per-vault queue inside the unit that commits it, and it MUST NOT wait for an apply, a save or a rebuild of the due-state projection. One drainer per vault SHALL apply the queue in commit order. The observation family SHALL store the route that the vault owner gets, and each reader SHALL filter it under its own claims. With the switch off, the deltas SHALL run in the leaf as before the change.

#### Scenario: A save does not wait for projection work

- **WHEN** the drainer applies items or a save of the projection file runs
- **THEN** a save commits on the store thread without waiting for either

#### Scenario: Deltas apply in commit order

- **WHEN** a Records write that reflects an observation commits after the observation's save
- **THEN** the projection records the reflection, whichever request worker finishes first

#### Scenario: A restricted caller's own observation routes to a hidden collection

- **WHEN** a restricted caller saves an observation whose owner-level route is a collection hidden from that caller
- **THEN** that caller's due-state counts and coverage leave the observation out
- **AND** the reply names no hidden collection

#### Scenario: A save's deltas do not apply in time

- **WHEN** a save's due-state items are not applied within their allowance
- **THEN** the reply leaves the due block out and marks it `sync: unavailable` with the reason `projection_behind`
- **AND** the items still apply when the drainer's snapshot opens
- **AND** a replay returns the same mark

#### Scenario: The switch is off

- **WHEN** `EXOMEM_STORE_WRITE_WORKER` is off
- **THEN** each due-state delta runs in its leaf as before the change
- **AND** the due-state rebuild runs only when the projection is missing

### Requirement: A Lost Due-State Delta Is Rebuilt Without Losing Later Ones

With `EXOMEM_STORE_WRITE_WORKER` on, the due-state projection SHALL record the commits that it covers. A lost delta SHALL start the due-state rebuild. The rebuild SHALL publish while saves keep arriving, and it SHALL keep every delta that landed during it. Until it publishes, coverage and due-state reads SHALL say that they are incomplete.

#### Scenario: A lost delta is found at the next start

- **WHEN** the process stops after a commit and before a save holds that commit's delta
- **THEN** the next start runs the due-state rebuild
- **AND** the rebuilt projection reflects that commit

#### Scenario: A delta that another process saved is kept

- **WHEN** another process commits and saves its delta to the projection file while this process holds the projection in memory
- **THEN** this process does not replace that file with its own payload
- **AND** the due-state rebuild runs, and the rebuilt projection reflects the commits of both processes

#### Scenario: The rebuild keeps what landed during it

- **WHEN** saves commit while the due-state rebuild builds
- **THEN** the rebuild publishes
- **AND** every delta of those saves is present after the publish, including a delta into a collection whose earlier delta was lost

#### Scenario: A lost delta waits for its rebuild

- **WHEN** a lost delta waits for its rebuild
- **THEN** coverage reads `complete: false`
- **AND** due-state reads carry the incomplete mark

#### Scenario: A create waits for the rebuild

- **WHEN** a collection create waits for the store's readers while the due-state rebuild builds
- **THEN** the create waits for at most one slice of the rebuild
- **AND** no store snapshot stays open for the whole rebuild

#### Scenario: The rebuild could not read the whole store

- **WHEN** the store refuses a slice of the rebuild for too long, or a collection is imported, exported or moved to another folder while the rebuild builds
- **THEN** the rebuild publishes nothing, and the incomplete mark stays
- **AND** the rebuild starts again

### Requirement: Store-Thread Occupancy Is Recorded Per Take

The collection store SHALL record each request it takes and each background tick: request id, execution mode, call site, seconds on the store thread and the thread's CPU seconds. Timing SHALL start at the take, so queue wait stays separate. It SHALL also export the WAL frames that open snapshots hold and the publications it refused. A record SHALL hold no vault content.

#### Scenario: A save's occupancy is attributable

- **WHEN** a save runs on the store thread
- **THEN** its record gives the seconds and the CPU seconds on the store thread by execution mode and call site
- **AND** the save's queue wait is not part of those seconds

#### Scenario: A background tick is recorded

- **WHEN** the store thread derives owed work for one slice
- **THEN** a record exists for that tick

#### Scenario: An open snapshot holds the write log

- **WHEN** a reader's snapshot keeps WAL frames from being copied
- **THEN** the held frame count is exported with the refused publications
