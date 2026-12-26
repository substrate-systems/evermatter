# attention-queue Delta

## MODIFIED Requirements

### Requirement: A maintained due-state projection with honest invalidation

The system SHALL maintain a due-state projection that holds each category's count of open items and a bounded list of top item references. A write SHALL update the categories that it can affect. A `check_by` that passes at midnight SHALL surface without any write. The reconcile path SHALL heal out-of-band edits. Missing or unreadable state SHALL be recomputed in full. The projection SHALL never be computed by a full audit inside a mutation.

#### Scenario: Midnight surfaces a prediction without a write

- **WHEN** a prediction's `check_by` date passes with no intervening mutation
- **THEN** the background builds the due list of the new day for each recent reader without waiting
  for a request
- **AND** the next served projection reflects the new open item, or says that later changes may be
  missing until that build has ended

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

A bootstrap reply under a request budget SHALL take the due list from the last finished build for its reader. When none can answer, it SHALL build the list itself in the time that it may take for the list, once for each reader and process until one such build succeeds. It SHALL NOT wait for any other build. A reply without a list SHALL say `being_built`, or `read_failed` when the last build of the list or of the projection failed. Both SHALL be distinct from an empty list.

#### Scenario: The service restarts

- **WHEN** a conversation starts after a restart, before any build of this process has finished
- **THEN** the reply builds the list itself and carries it

#### Scenario: The list takes longer than the reply may take

- **WHEN** no finished list exists, and the reply's own build does not end in the time for the list
- **THEN** the reply reports the due list as `being_built`, and the next reply does not try again
- **AND** the background builds that reader's list without a second request

#### Scenario: Another build of the list is running

- **WHEN** the background, another reply or another process is building the same list
- **THEN** the reply does not wait for it

#### Scenario: The build fails

- **WHEN** no finished list exists and the last build of the list, or the last rebuild of the projection, failed
- **THEN** the reply reports `read_failed` until a build succeeds

### Requirement: The background builds the due list before a conversation needs it

The background SHALL build the due list of each recent reader of start replies after a change of the projection or the review state, and when time alone makes an item due. The vaults of a host SHALL NOT all build at midnight. When a server process starts, in either storage mode, it SHALL build the list of the owner without connector limits, and first a projection that is missing or unusable. Any other reader's first start reply SHALL ask for the build. A one-shot command SHALL ask for none.

#### Scenario: The projection changes while nobody asks

- **WHEN** a change of the projection is stored and no conversation starts
- **THEN** the background builds the list of each recent reader once
- **AND** a conversation that starts after these builds gets the new list without `as_of`

#### Scenario: An item is dismissed while nobody asks

- **WHEN** a person dismisses an item, and no conversation starts before the next background build ends
- **THEN** the first reply after that build has the list without that item, and carries no `as_of`

#### Scenario: A local client starts a process for a conversation

- **WHEN** a local client starts a server process for each conversation, in either storage mode, and the projection is stored
- **THEN** the first start reply of each process carries the due list, also when it is the first call

#### Scenario: A server process starts without a usable projection

- **WHEN** a server process starts, and the stored projection is missing, unreadable or of an older version
- **THEN** the background rebuilds the projection and then builds the owner's list, without a conversation

### Requirement: Background builds of the due list leave a processor core mostly free

After its builds the background SHALL pause ten times as long as they took, and at least a minute. Changes in that time SHALL share one build. A start reply that knows of a change SHALL NOT wait for the end of the pause to ask for a build. The background SHALL try a failed build once more after five minutes, or after the pause when that is longer. A build that runs longer than ten minutes SHALL count as failed for the replies, and SHALL be logged once, when the next request for a build comes.

#### Scenario: Pages are saved all the time and no conversation starts

- **WHEN** the projection changes again and again after a background build
- **THEN** the next background build starts only after the pause, and it holds all these changes

#### Scenario: A background build fails

- **WHEN** a build fails and no conversation starts
- **THEN** the background tries it once more, and a second failure leaves the next try to the next change, the next day or a start reply

#### Scenario: A build does not end

- **WHEN** a build has run for longer than ten minutes, and the reader has no finished list
- **THEN** a start reply says `read_failed`

### Requirement: A start reply names the time of an older due list

When the reply knows of a change after the build, or a read fails or is cut, it SHALL ask for a build and SHALL NOT wait for it. When it answers from the older list, a reader from whom nothing is withheld SHALL get `as_of`, the time of that list. A build that is only old SHALL be renewed without `as_of`. An item that the current projection or review state no longer holds as due SHALL be left out at once.

#### Scenario: A page became due after the build

- **WHEN** a second item becomes due after the last finished build and a conversation starts before the next build ends
- **THEN** the reply carries the first item and `as_of` at once, however soon that build would end
- **AND** a reply after that build carries both items without `as_of`

#### Scenario: Nothing is known to have changed

- **WHEN** a conversation starts more than five minutes after the last build, and the reply knows of no change since
- **THEN** the reply carries the list without `as_of`, and asks for a build unless the background pauses

#### Scenario: Several reads are cut

- **WHEN** three start replies in a row run out of time for the list while a build for the same state runs
- **THEN** no second build of that state is made

### Requirement: A start reply tells a restricted reader nothing of hidden changes

A known change, the time of a build and the next due time are facts of the whole vault. A start reply to a reader that something is withheld from SHALL NOT carry them. It SHALL say `incomplete: later_changes_may_be_missing` each time that it carries a list, also when nothing changed or is due. A finding over several pages SHALL leave the reader's older list only when it changed in what the reader may see.

#### Scenario: A hidden page becomes due

- **WHEN** a page that is withheld from the reader becomes due between two of his start replies
- **THEN** both replies carry the same due list, byte for byte

#### Scenario: A withheld record joins a finding

- **WHEN** a record that is withheld from the reader joins a finding on his list, and no build has ended since
- **THEN** his next start reply still carries that finding

### Requirement: Each start reply releases the kept due list again

Each reply SHALL ask the release plane again for every page of the build. A page that the reader can no longer read, gone or withheld alike, SHALL take the items that do not hold without it off the list, and no others. A list SHALL NOT be served when he can now read a page that was withheld from the build, or when his right to the owner's queues changed. A build SHALL be reused only for a reader with the same audience, purpose and denied scopes.

#### Scenario: A page is withheld after the build

- **WHEN** the caller may no longer see a page that the list was built with, also because another page that decides for it changed
- **THEN** the reply carries no item and no count that needs that page, and keeps the other items

#### Scenario: A page of the list is deleted or moved

- **WHEN** a page of the list is deleted, or moved, also into a folder that the reader may not see, and no build has ended since
- **THEN** the reply keeps the items of the other pages, also the findings about the roles of those pages
- **AND** a reader from whom nothing is withheld gets `as_of`, and the reply asks for a build

#### Scenario: A restricted reader cannot tell what became of a page

- **WHEN** a page of a restricted reader's list is deleted, moved or withheld, and no build has ended since
- **THEN** his reply is the same in each case, byte for byte
- **AND** when each item of the page is about that page alone, it is the reply to a list on which that page never was

#### Scenario: A withheld page becomes readable

- **WHEN** the reader can read a page that was withheld from the build
- **THEN** the reply takes nothing from that build: it builds the list anew, or reports it as `being_built`

#### Scenario: Two connectors of the owner have different limits

- **WHEN** one connector is denied a scope that another may read, and both start conversations
- **THEN** each gets the list of the pages that it may read, and keeps it when the other asks
