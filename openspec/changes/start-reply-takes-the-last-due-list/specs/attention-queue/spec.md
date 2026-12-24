# attention-queue Delta

## MODIFIED Requirements

### Requirement: A maintained due-state projection with honest invalidation

The system SHALL maintain a due-state projection that holds each category's count of open items and a bounded list of top item references. A write SHALL update the categories that it can affect. A `check_by` that passes at midnight SHALL surface without any write. The reconcile path SHALL heal out-of-band edits. Missing or unreadable state SHALL be recomputed in full. The projection SHALL never be computed by a full audit inside a mutation.

#### Scenario: Midnight surfaces a prediction without a write

- **WHEN** a prediction's `check_by` date passes with no intervening mutation
- **THEN** the background builds the due list of the new day without waiting for a request
- **AND** the next served projection reflects the new open item, or carries `as_of` with a time
  before the change while that build still runs

#### Scenario: A hidden item counts zero everywhere

- **WHEN** a due item exists on a page the requesting audience may not see
- **THEN** every count, reference list, and ordering served to that audience is identical to a
  vault where the item does not exist

#### Scenario: Damaged projection state recovers by recomputation

- **WHEN** the persisted projection is missing or unreadable at serve time
- **THEN** the current response carries no due item and returns without waiting for a vault-wide
  scan, and a start reply says that the list is being built
- **AND** exactly one process-local background rebuild recomputes the projection from
  canonical state and persists it when possible
- **AND** a later response may serve the rebuilt projection after it is ready
- **AND** no mutation fails or is delayed beyond the write-latency gates

## ADDED Requirements

### Requirement: A day boundary is a comparison with stored dates

The projection SHALL persist, for each category and page, the open items and the pending candidates that are not yet due, together with the date on which each becomes due. At a day boundary the system SHALL compare these dates and SHALL NOT scan the pages again.

#### Scenario: A pending candidate becomes due

- **WHEN** the stored date of a pending candidate comes
- **THEN** the candidate counts as open without another scan of the pages

### Requirement: The due-state projection is computed for each audience

The projection SHALL be computed per audience after egress projection. An item that the requesting audience may not see SHALL contribute nothing to any count, reference list, or ordering, on any surface. Its absence SHALL be indistinguishable from the item not existing.

#### Scenario: Every due item of a category is hidden

- **WHEN** the requesting audience may see none of the pages of a category's due items
- **THEN** that category reads for this audience as it does when nothing in it is due

### Requirement: A start reply takes its due list from the last finished build

A bootstrap reply under a request budget SHALL take the due list from the last build that the background finished for its reader. It SHALL NOT build the list itself while the projection can be stored. A reply without a finished list SHALL say `being_built`, or `read_failed` when the last build failed. Both SHALL be distinct from an empty list.

#### Scenario: The service restarts

- **WHEN** a conversation starts after a restart, before any build of this process has finished
- **THEN** the reply reports the due list as `being_built`, and the background builds the list without a request

#### Scenario: The build fails

- **WHEN** no finished list exists and the last build failed
- **THEN** the reply reports `read_failed` until a build succeeds

### Requirement: The background builds the due list before a conversation needs it

The background SHALL build the due list after a start of the service, after a change of the projection, and when the passing of time alone makes an item due. Changes that come close together SHALL share one build.

#### Scenario: The projection changes while nobody asks

- **WHEN** a change of the projection is stored and no conversation starts
- **THEN** the background builds the list of each recent reader once
- **AND** the next conversation gets the new list without `as_of`

### Requirement: A start reply names the time of an older due list

When the reply knows of a change after the build, or a read fails or is cut, it SHALL ask for a build. It SHALL wait for that build no longer than its own allowance for the list, then answer from the older one. When a later change may be missing, the due block SHALL carry `as_of`, the time of the build. An item that the current projection or review state no longer holds as due SHALL be left out at once.

#### Scenario: A page became due after the build

- **WHEN** a second item becomes due after the last finished build and a conversation starts before the next build ends
- **THEN** the reply carries the first item and `as_of`
- **AND** a reply after that build carries both items without `as_of`

#### Scenario: Several reads are cut

- **WHEN** three start replies in a row run out of time for the list while a build for the same state runs
- **THEN** no second build of that state is made

### Requirement: Each start reply releases the kept due list again

Each reply SHALL ask the release plane again for every page that the build asked about. A list SHALL NOT be served once any of these answers, or the caller's right to the owner's queues, is different. A build SHALL be reused only for a reader with the same audience, purpose and denied scopes.

#### Scenario: A page is withheld after the build

- **WHEN** the caller may no longer see a page that the list was built with, also because another page that decides for it changed
- **THEN** the reply carries no item and no count of that list

#### Scenario: Two connectors of the owner have different limits

- **WHEN** one connector is denied a scope that another may read, and both start conversations
- **THEN** each gets the list of the pages that it may read, and keeps it when the other asks
