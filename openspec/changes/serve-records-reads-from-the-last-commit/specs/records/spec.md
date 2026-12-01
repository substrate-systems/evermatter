## ADDED Requirements

### Requirement: A Records Read Never Waits For The Store Thread

A read-only Records or Planning invocation that the service routes to a vault's collection store SHALL run on the request's own thread over one snapshot of the store's last commit, whether the store thread is busy or idle. It MUST NOT queue on the store thread, and MUST NOT be refused `COLLECTION_STORE_BUSY` because a write, a maintenance job or a tick occupies that thread. Routing SHALL decide by the read classification, never by a list of command names, actions or arguments.

#### Scenario: A maintenance job holds the store thread

- **WHEN** a maintenance job holds the store thread
- **AND** the owner queries a collection that has a held candidate
- **THEN** the query returns the rows of the last commit
- **AND** it is not refused `COLLECTION_STORE_BUSY`

#### Scenario: One long save holds the store thread

- **WHEN** one save runs on the store thread for longer than the mutation timeout
- **AND** a caller describes a collection and queries Planning items
- **THEN** each read answers from the last commit before the save ends

#### Scenario: The store thread is idle

- **WHEN** the store thread has no request and no maintenance tick
- **THEN** a read takes the same snapshot route as on a busy store

#### Scenario: The store is not open

- **WHEN** the store is still opening, or a takeover is still pending at the read's deadline
- **THEN** the read answers a refusal that names why the store is not open
- **AND** it never waits for a write on the store thread

### Requirement: A Snapshot Read Releases Only What The Rules Permit At Its Commit

A snapshot read SHALL keep a writer that refuses every write bound for the whole read, and SHALL apply the caller's Access rules, release policy, delegated authorization and lifecycle checks at the commit it read. Before it returns a page it SHALL recheck writer authority, the policy and Access fingerprint of its decision and its contributors, and SHALL commit any required disclosure receipt. A change MUST withhold the page.

#### Scenario: A restricted caller reads while the store thread is held

- **WHEN** a caller whose Access rules withhold some rows queries a collection while a job holds the store thread
- **THEN** the caller gets the rows, counts and withheld marks that it gets on an idle store at the same commit
- **AND** its disclosure receipt commits before the page returns

#### Scenario: The rules change during the read

- **WHEN** the release policy or the Access rules change after the read decided and before it returns
- **THEN** the read withholds the page
- **AND** it can read one fresh snapshot within its original budget
- **AND** a second change returns a retryable refusal

#### Scenario: A whole-vault aggregate for a restricted caller

- **WHEN** a restricted caller asks for an aggregate that reduces every page while the store thread is held
- **THEN** the caller gets the same `audience_restricted` answer that it gets on an idle store

### Requirement: Snapshot Reads Share Bounded Readers

Snapshot reads of one store SHALL share a bounded number of query readers, set by the runtime resource policy. A read SHALL wait for a reader within its acceptance deadline, and one client MUST NOT hold more than half of the readers. A read that gets no reader SHALL answer the retryable `QUERY_BUSY` with a retry hint. While a WAL checkpoint waits for readers past its page limit, new snapshots SHALL wait until it completes.

#### Scenario: One client fans out

- **WHEN** one client sends more concurrent reads than its share of the readers
- **THEN** a read from another client still gets a reader within its deadline

#### Scenario: Every reader stays busy

- **WHEN** no reader frees within the read's acceptance deadline
- **THEN** the read answers `QUERY_BUSY` with a retry hint
- **AND** it does not queue on the store thread

#### Scenario: Reads overlap without a gap

- **WHEN** reads overlap without a gap while the WAL is past its checkpoint limit
- **THEN** new snapshots wait until the checkpoint resets the WAL
- **AND** every waiting read then answers

### Requirement: An Owner's Read Says When Accepted Saves Are Not In Its Answer

When the write intake holds accepted saves that have not committed, a snapshot read by an owner with unrestricted access SHALL answer from the last commit and SHALL say in its outcome that saves still being applied may be missing, with their count capped at 100. Its diagnostics SHALL name the commit it read. A read by any other caller MUST NOT show that count.

#### Scenario: A save waits in the write intake

- **WHEN** the intake holds one accepted save that has not committed
- **AND** the owner queries a collection
- **THEN** the answer lists the committed rows
- **AND** it says that one save is still being applied and may be missing

#### Scenario: A restricted caller reads while saves wait

- **WHEN** the intake holds accepted saves
- **AND** a restricted caller queries a collection
- **THEN** the answer does not mention the saves or their count

### Requirement: The Records Load Target Holds While The Store Thread Is Held

The filtered-page bounds of "Records records its load target" SHALL hold while one request holds the store thread for the whole measurement and saves arrive at the vault rate of the load target. The store load drill SHALL report, for that cell, the reads refused `COLLECTION_STORE_BUSY`, the reads run on the store thread by exit reason and the wait for a query reader.

#### Scenario: The contended Records cell

- **WHEN** the contended Records cell of the store load drill runs
- **THEN** filtered pages meet their bounds at 5,000 and 100,000 rows
- **AND** no read is refused `COLLECTION_STORE_BUSY`
- **AND** no read runs on the store thread
