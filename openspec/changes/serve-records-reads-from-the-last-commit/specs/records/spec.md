## ADDED Requirements

### Requirement: A Store Read Answers Beside The Store Thread

A read-only invocation routed to a collection store, such as a Records, Planning or curation read, SHALL run on the request's own thread over one snapshot of the last commit, unless an interim exit queues it. It MUST NOT queue behind store-thread work or wait for derivation. Within its deadline it MAY wait for an admitted writer, its connection's save, a takeover's settlement or installation, the coordinator slot or a governance-store lock. Routing SHALL use only the read classification.

#### Scenario: A maintenance job holds the store thread

- **WHEN** a maintenance job holds the store thread
- **AND** the owner has no save that runs on the store thread or waits for it
- **AND** the owner queries a collection that has a held candidate
- **THEN** the query returns the rows of the last commit
- **AND** it is not refused `COLLECTION_STORE_BUSY`

#### Scenario: One long save holds the store thread

- **WHEN** one save runs on the store thread for longer than the mutation timeout
- **AND** a caller over another login or door describes a collection, queries Planning items and previews a curation
- **THEN** each read answers from the last commit before the save ends

#### Scenario: A save over the caller's connection is still running

- **WHEN** a save that the owner sent over one login runs on the store thread or waits for it
- **AND** the owner queries the collection that the save writes over the same login, from that chat or another
- **THEN** the query waits for the save, within the query's deadline, and returns rows that hold it
- **WHEN** the save outlasts the query's deadline
- **THEN** the query answers `QUERY_BUSY`, never `COLLECTION_STORE_BUSY`, and says that a save from this login, which may be another chat's, is still running
- **WHEN** the owner's acquisition downloads an original beside the store thread instead of a save
- **THEN** the query answers from the last commit without waiting for the download

#### Scenario: A queued save is replayed on the store thread

- **WHEN** the write intake replays a queued save of the owner's login on the store thread or waits for it
- **AND** the owner queries the collection that the save writes over the same login, from any chat
- **THEN** the query answers from the last commit without waiting for the replay
- **AND** a save that the same login sent directly, still running, keeps holding the query as in the scenario above

#### Scenario: A save whose caller left with an open receipt is still running

- **WHEN** a save of the owner's login outlasts its caller's wait, so the caller leaves on `MUTATION_ACKNOWLEDGEMENT_PENDING`, with an open receipt or without one, and the save keeps running on the store thread
- **AND** the owner queries the collection that the save writes over the same login
- **THEN** the query waits for the save, as in the scenario above, until the save ends or the query's deadline passes
- **AND** task 6.1 lifts that wait for an open-receipt save once the reply's block names it

#### Scenario: A background filer's save is still running

- **WHEN** the import filer or a link acquisition files a save for the owner's login on the store thread, whether or not the filing names the queried collection
- **AND** the owner queries a collection over the same login
- **THEN** the query answers from the last commit without waiting for the filing

#### Scenario: Derivation lags

- **WHEN** acknowledged saves are not yet derived, while the store thread derives them or runs other work
- **THEN** a read answers at once from its snapshot, whose collection rows committed with their saves
- **AND** a lookup of a page by its id reads a page whose rows still derive from the page's stored bytes
- **AND** a lookup that cannot read every such page answers `DERIVED_BEHIND` instead of a false absence

#### Scenario: The store thread is idle

- **WHEN** the store thread has no request and no maintenance tick
- **THEN** a read takes the same snapshot route as on a busy store

#### Scenario: The store is not open

- **WHEN** the store is still opening at the read's deadline
- **THEN** the read answers a refusal that names why the store is not open
- **AND** its body never runs on the store thread

#### Scenario: The takeover of the writer stays pending

- **WHEN** the takeover of the writer is pending, and its recheck is not due or the read's empty admission unit rechecked it
- **AND** the takeover lets reads of the store's local copy continue
- **AND** no settlement refusal stands for the lease token
- **THEN** the read answers from the snapshot route, beside the writer that the takeover admitted for reads
- **AND** import status and a preview read, which borrow that writer, also answer beside the store thread
- **AND** it sends no admission unit while that writer stays open and the recheck is not due
- **AND** a background read that never queues is refused busy instead of reading that writer
- **AND** a write is still refused
- **AND** a read that names by its path a collection the store does not admit answers the store's own refusal
- **AND** a query by that collection's title answers `INVALID_COLLECTION_PATH`, which design D5 records as old debt

#### Scenario: The vault replica arrives while reads run beside the pending takeover

- **WHEN** reads run beside the writer of a pending takeover and the vault replica arrives
- **THEN** settlement waits up to 1 s for the borrows and release steps of those reads to end, and holds new ones until then
- **AND** an adoption first waits, within the same 1 s, for the reads that hold a slot of the reader gate, and holds new snapshots at the gate until its installation ends
- **AND** an adoption whose slot holders outlast that 1 s keeps the writer open for the next read
- **AND** when they end within that 1 s, the next write settles the takeover and commits
- **AND** a read waits for the settlement, the installation included, only within its own deadline, then answers `COLLECTION_STORE_BUSY` that names the settlement, or the missing writer once its units ran, never `QUERY_TIMEOUT`
- **AND** a read never waits for it while it holds the vault's receipt lock
- **WHEN** the reads outlast that 1 s
- **THEN** the write answers `COLLECTION_STORE_BUSY` that says when to send it again
- **AND** settlement runs again only after a pause that grows while the takeover stays busy, so it does not run for every read or write

#### Scenario: A settlement refusal stands for the takeover

- **WHEN** the settlement of a pending takeover refused, and the refusal stands for the lease token
- **THEN** a read answers that refusal on either route
- **AND** so does a read whose empty admission unit ran before the refusal was recorded

#### Scenario: The admission units keep leaving no writer

- **WHEN** each empty admission unit of a read runs and leaves no writer to read beside, because the lease was released again or its token has no open writer
- **THEN** the read sends the next unit after a pause that doubles up to a cap
- **AND** by its acceptance deadline, or its Records wall when that ends first, it answers `COLLECTION_STORE_BUSY` with a message that names the missing writer
- **AND** it answers neither `QUERY_TIMEOUT` nor `QUERY_BUSY` for a wait that the deadline ended while no writer was open

#### Scenario: The read's unit opens a writer and every reader slot stays held

- **WHEN** a read's empty admission unit opens a writer
- **AND** no slot of the reader gate frees by the read's acceptance deadline
- **THEN** the read answers `QUERY_BUSY` with a retry hint, not the missing writer

#### Scenario: The first save after an idle release holds the store thread

- **WHEN** the store released its writer while idle
- **AND** the next save takes the writer back, then holds the store thread
- **THEN** a read that arrives while the save runs answers from the last commit before the save ends

#### Scenario: A queued read meets the held coordinator slot

- **WHEN** an interim exit queues a read that asks the coordinator about its lease
- **AND** another read holds the coordinator's sole passive slot
- **THEN** the queued read answers `WRITER_COORDINATOR_UNAVAILABLE` at once
- **AND** the store thread takes its next request

### Requirement: A Snapshot Read Releases Only What The Rules Permit At Its Commit

A snapshot read SHALL keep a writer that refuses every write bound for the whole read, and SHALL apply the caller's Access rules, release policy, delegated authorization and lifecycle checks at the commit it read, within the Records row-visit allowance. Before returning a page it SHALL recheck writer authority, its contributors and a stat or fingerprint of each of those inputs, and commit any disclosure receipt. A compared value that differs at its last comparison MUST withhold the page.

#### Scenario: A restricted caller reads while the store thread is held

- **WHEN** a caller whose Access rules withhold some rows queries a collection while a job holds the store thread
- **THEN** the caller gets the rows, counts and withheld marks that it gets on an idle store at the same commit
- **AND** its disclosure receipt commits before the page returns

#### Scenario: The rules change during the read

- **WHEN** a stat or fingerprint that the read's decision read of its release policy or Access rules differs at the read's last comparison of it
- **THEN** the read withholds the page
- **AND** it can read one fresh snapshot within its original budget
- **AND** a second change answers `QUERY_RELEASE_CHANGED`

#### Scenario: A lifecycle marker is made after the decision

- **WHEN** a governed deletion of a page that the read reads writes its lifecycle marker after the read decided and before the read's last recheck
- **AND** the vault's markers did not already fail closed, which withholds every governed page
- **THEN** the read withholds the page
- **AND** its one fresh snapshot withholds the deleted page, as a read that starts after the deletion does

#### Scenario: A delegated session expires after the decision

- **WHEN** the delegated authorization session of a read expires after the read decided and before the read's last recheck
- **THEN** the read withholds the page
- **AND** its one fresh snapshot answers as a read that starts after the expiry does

#### Scenario: A restricted read over a large collection

- **WHEN** a restricted caller whose release differs by row queries a collection of 100,000 rows on the snapshot route
- **THEN** the read ends within the Records deadline with its page, or is refused `QUERY_COST_LIMIT` or `QUERY_TIMEOUT` and returns no rows

#### Scenario: A whole-vault aggregate for a restricted caller

- **WHEN** a restricted caller asks for an aggregate that reduces every page while the store thread is held
- **THEN** the caller gets the same `audience_restricted` answer that it gets on an idle store

### Requirement: A Read Answers From One Commit

A store read SHALL read one commit through each reader that its body opens beside its pinned one: title lookup, the reference reports of `links` and `inspect`, and the row session of a Records query. A commit on a collection that such a reader reads SHALL make the read start again until its deadline, then answer `QUERY_RELEASE_CHANGED`. A commit elsewhere MUST NOT refuse it. Title lookup's revalidation and the short internal readers read their own data and MAY read a later commit.

#### Scenario: A commit lands on the read's collection between its pin and a reader that its body opens

- **WHEN** a save commits to the read's collection after the read pinned its snapshot and before its body opens a query session of its own
- **THEN** the read answers from one commit and never from rows of the later commit under pages of the pinned one
- **AND** it reads again from a fresh pin

#### Scenario: Commits on the read's collection last until its deadline

- **WHEN** commits on the read's collection keep landing until the read's deadline
- **THEN** the read answers `QUERY_RELEASE_CHANGED` at its deadline, not before

#### Scenario: A release is stale on a route that reads from a pin of its own

- **WHEN** the release of a title lookup or an inspection is stale at its first try and again at the fresh snapshot
- **THEN** the read answers `QUERY_RELEASE_CHANGED` after those two tries
- **AND** it does not read again until its deadline

#### Scenario: Saves land in another collection throughout a read

- **WHEN** saves commit to another collection while a read runs
- **THEN** the read answers its rows
- **AND** it is never refused `QUERY_RELEASE_CHANGED`

### Requirement: A Store Read Refuses With Its Own Codes

A snapshot read SHALL answer `COLLECTION_STORE_BUSY` only for an unpublished create, no writer if never queued, or past its deadline a lease move or lock, no writer after its units or a takeover settling. Changing releases, rules or collections answer `QUERY_RELEASE_CHANGED`; no free reader, its caller's late save or a release or governance lock `QUERY_BUSY`; a silent coordinator `WRITER_COORDINATOR_UNAVAILABLE`; a spent allowance `QUERY_TIMEOUT` or `QUERY_COST_LIMIT`.

#### Scenario: A refusal names the next step

- **WHEN** a snapshot read is refused with one of these codes other than `QUERY_TIMEOUT` and `QUERY_COST_LIMIT`
- **THEN** the refusal names the next step

#### Scenario: An interim exit queues a read

- **WHEN** an interim exit sends a read to the queue route
- **THEN** the read answers as the queue route does, with the queue's refusals

#### Scenario: A fresh snapshot cannot be served

- **WHEN** the fresh snapshot of a read finds no free reader
- **THEN** the read answers `QUERY_BUSY`
- **WHEN** it finds that the collection no longer suits the snapshot route
- **THEN** the read answers `QUERY_RELEASE_CHANGED`
- **AND** neither answers `COLLECTION_STORE_BUSY`

#### Scenario: Authority changes twice during a read

- **WHEN** the writer authority changes after a read decided, and again after its fresh snapshot
- **THEN** the read answers `QUERY_RELEASE_CHANGED`, not `COLLECTION_STORE_BUSY`

#### Scenario: An export flush waits behind a held store thread

- **WHEN** an export flush waits for the store thread while a job holds it
- **AND** a caller queries a collection
- **THEN** the query answers from the last commit without waiting for the flush

#### Scenario: A move of the lease outlasts the deadline

- **WHEN** an idle release or a shutdown is still running at the read's deadline
- **THEN** the read answers `COLLECTION_STORE_BUSY` with a message that names the move of the lease

#### Scenario: The coordinator does not answer within the read's deadline

- **WHEN** a read on its own thread asks the coordinator about its lease
- **AND** neither the coordinator's answer nor its sole passive slot comes before the read's deadline or the coordinator's timeout
- **THEN** the read answers `WRITER_COORDINATOR_UNAVAILABLE` with a message that names the coordinator

#### Scenario: A lock on the governance store outlasts the read

- **WHEN** a write holds the governance store's lock past a read's deadline
- **THEN** the read stops waiting at its deadline
- **AND** it answers `QUERY_BUSY` with a message that names the governance store

### Requirement: Snapshot Reads Pass One Bounded Reader Gate

A store read SHALL hold one slot of its store's gate for all the readers it opens. It MUST NOT take the internal-reader reserve, nor one client over half the slots, both set by the resource policy. It SHALL wait for a free slot within its acceptance deadline, then answer `QUERY_BUSY`, or `COLLECTION_STORE_BUSY` at a gate that an adoption closed. It SHALL free its slot between tries and end them within its read lifetime. The gate SHALL close only for the WAL copy or an adoption's installation.

#### Scenario: One client fans out

- **WHEN** one client sends more concurrent store reads than its share of the slots
- **THEN** a store read from another client still gets a slot within its deadline

#### Scenario: Store reads fill their slots during a recall

- **WHEN** every store-read slot is in use
- **AND** a recall needs a reader for its subject records
- **THEN** the recall takes a reserve slot and is not refused `QUERY_BUSY`

#### Scenario: Every slot holds a read that opens a nested read

- **WHEN** every store-read slot holds a title lookup or a link projection that opens its own read session
- **THEN** each nested read reuses its outer read's slot
- **AND** every read answers without `QUERY_BUSY`

#### Scenario: A collection under constant writes does not hold the readers of the others

- **WHEN** two reads of a collection that is written without pause keep reading again
- **THEN** each holds a slot only while a try runs
- **AND** a read of another collection gets a slot and answers

#### Scenario: A read that reads again ends at its read lifetime

- **WHEN** commits on its collection keep a read reading again
- **THEN** the read answers `QUERY_RELEASE_CHANGED` when its lifetime ends, also while it waits for a slot for its next try
- **AND** that lifetime is the Records deadline for a Records or Planning query
- **AND** it is the completion budget for any other read until task 3.2 gives its class a lifetime
- **AND** outside an active `request_budget.checking` scope, that budget for an MCP read ends 45 s after the request began: the request budget of 50 s less its delivery reserve of 5 s

#### Scenario: Every slot stays busy

- **WHEN** no store-read slot frees within the read's acceptance deadline
- **THEN** the read answers `QUERY_BUSY` with a retry hint
- **AND** it does not queue on the store thread

#### Scenario: A unit holds the store thread while the WAL is past its limit

- **WHEN** a unit holds the store thread and the WAL holds frames past its checkpoint limit
- **THEN** the gate stays open and new snapshots open

#### Scenario: The store thread copies the WAL

- **WHEN** the store thread starts its truncating WAL copy while snapshots are open
- **THEN** new store reads wait at most one read lifetime plus the copy
- **AND** the copy resets the WAL once the open snapshots end

#### Scenario: A read meets the gate that an adoption closed

- **WHEN** a takeover's settlement has closed the gate to install the vault replica over the store file
- **AND** a new store read waits at the gate until its acceptance deadline
- **THEN** the read answers `COLLECTION_STORE_BUSY` that names the settlement, not `QUERY_BUSY`

### Requirement: Internal Readers And The WAL Copy Do Not Starve Each Other

A short internal reader SHALL NOT wait for a slot, but SHALL wait for a gate that the truncating WAL copy or an adoption has closed, within its caller's deadline and the closure's bound: the drain bound plus `COPY_WAIT_SECONDS` (1.0 s). A copy or an installation that outlasts that bound refuses the reader `QUERY_BUSY`. A truncating attempt that leaves frames SHALL NOT repeat before one read lifetime plus a backoff.

#### Scenario: An internal reader meets the gate during the WAL copy

- **WHEN** the store thread has closed the gate for its truncating WAL copy
- **AND** a recall needs a reader for its subject records
- **THEN** the recall waits for the gate to reopen within its deadline
- **AND** it is not refused `QUERY_BUSY` while it waits
- **AND** it is refused at once when the gate is open and every slot is in use

#### Scenario: A truncating copy leaves frames behind

- **WHEN** a truncating attempt ends with frames past the limit because a snapshot outlived the drain
- **THEN** the gate reopens
- **AND** the next truncating attempt starts no sooner than one read lifetime plus the retry backoff after it ended

### Requirement: A Store Read Names The Caller's Unsettled Writes

A Records or Planning read reply SHALL carry the caller's `unsettled_writes` block, as a recall reply does. It SHALL also name, in a sentence of their own, the caller's writes that the store thread runs or has queued, by title and idempotency key or request id, with how to get their outcome. It SHALL show only the caller's own writes, and a delegated session SHALL get none. Diagnostics SHALL name the pinned commit.

#### Scenario: A save outlasts its acknowledgement

- **WHEN** the owner's save answered `MUTATION_ACKNOWLEDGEMENT_PENDING` and still runs on the store thread
- **AND** the owner queries the collection that the save writes
- **THEN** the answer lists the committed rows
- **AND** its `unsettled_writes` block names that save by its idempotency key as still being applied, not lost
- **AND** it tells the owner to repeat the same call with that key to get the outcome

#### Scenario: Another caller's save is pending

- **WHEN** another caller's save waits in the write intake
- **AND** a caller queries a collection
- **THEN** the caller's block does not count that save

### Requirement: The Records Load Target Holds While The Store Thread Is Occupied

The filtered-page bounds of "Records records its load target" SHALL hold at the vault save target while a maintenance job runs units, some longer than the mutation timeout. The drill's saver SHALL target 2.4 saves per second into the linked collection. The drill SHALL report achieved commit rates for the vault and each collection by cell and policy window, `COLLECTION_STORE_BUSY` refusals, store-thread read exit reasons, reader-gate wait, and save latency with and without readers.

#### Scenario: The contended Records cell

- **WHEN** the contended Records cell reaches the vault's load target, with eight reading clients of which one is restricted
- **THEN** filtered pages meet their bounds at 5,000 rows for every client and at 100,000 rows for the owners
- **AND** no store read is refused `COLLECTION_STORE_BUSY`
- **AND** after the last stage, no store read runs on the store thread
