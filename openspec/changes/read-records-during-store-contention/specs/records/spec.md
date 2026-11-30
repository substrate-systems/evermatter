## ADDED Requirements

### Requirement: An ordinary Records query can read during store work

When the service admits the query to an independent snapshot, it SHALL answer without waiting for the store thread. Source proof, selected rows, and returned version SHALL come from the same committed snapshot. The query SHALL keep its existing deadline and release checks. Unavailable authority or capacity keeps the ordinary refusal contract.

#### Scenario: A held store request does not block a filtered page

- **WHEN** the service detects a competing request or maintenance turn on the store thread
- **AND** a reader slot is available
- **AND** an owner with unrestricted access and an empty release policy sends a filtered query on a non-derived summary collection
- **AND** the service verifies that the collection has no held candidates within the admission allowance
- **AND** the service verifies current authority within the query budget
- **THEN** the service admits release of the committed page within the Records budget
- **AND** a required disclosure receipt commits before the service returns that page

#### Scenario: A query needs the ordinary store release path

- **WHEN** a query requests one named row, an aggregate, or agent history, or would require an unbounded release census
- **THEN** the service uses its ordinary store route and release checks

#### Scenario: A plan's items query needs a whole read

- **WHEN** the store thread is busy with competing work
- **AND** an agent queries a plan's items
- **THEN** the service answers that query through its ordinary store route
- **AND** the query does not read a detached snapshot, because it reads the whole plan collection

#### Scenario: A row commits during the read

- **WHEN** an append commits after the query establishes its source proof
- **THEN** the query returns the rows and version of the snapshot it already opened
- **AND** a later query can return the appended row

#### Scenario: A selected row changes during the authority check

- **WHEN** a selected row changes while the query waits for final writer authority
- **THEN** the service withholds the earlier page after rechecking its contributors
- **AND** it can read a fresh committed page once within the original query budget
- **AND** a second contributor change returns a retryable refusal

#### Scenario: Writer ownership changes during the authority check

- **WHEN** a handoff retires the query's writer while the service waits for the coordinator
- **THEN** the service withholds the page even if the coordinator still recognises the lease token

#### Scenario: A fallback exhausts its Records allowance

- **WHEN** a queued fallback uses the last allowed row visit
- **AND** the query needs more row visits to complete
- **THEN** the service returns a cost refusal without starting another scan

#### Scenario: An owner page needs per-row point reads during contention

- **WHEN** a detached or bounded queued Records scan cannot decode a candidate within its batched read
- **THEN** the service returns a cost refusal without starting per-row point reads

#### Scenario: An admitted owner read changes wire authority around the receipt commit

- **WHEN** an unrestricted owner read uses the Records snapshot or its bounded fallback
- **AND** the service observes a wire authority change before disclosure admission
- **THEN** it withholds the page without committing its disclosure receipt
- **AND** if the receipt already committed, the service returns the authorized page
