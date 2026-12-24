## ADDED Requirements

### Requirement: A decision knows the review items of pages saved a moment ago

For a caller from whom nothing is withheld, a decision by id SHALL first use the stored due-state entries. The entries of each page committed after the point that they cover SHALL replace the stored ones of that page. One look-up SHALL check a limited number of such pages. Past the limit, and while the stored entries cover no point, the service SHALL refuse with `REVIEW_QUEUES_WARMING` and SHALL NOT report the item as missing.

#### Scenario: The item of a page that was saved a moment ago

- **WHEN** a save returns a new review question and the caller dismisses it by its id before the background index holds the page
- **THEN** the decision is saved and no review queue is read

#### Scenario: The page changed or was deleted

- **WHEN** the page of the named item changed so that its item has another fingerprint
- **THEN** the decision is refused `STALE_ITEM` with the current id
- **AND** when the page was deleted instead, the decision is refused `ITEM_NOT_FOUND`

#### Scenario: Too many pages are newer than the index

- **WHEN** more pages than the limit were committed after the covered point, or the index covers no point
- **THEN** the decision is refused `REVIEW_QUEUES_WARMING` with `committed: false`
- **AND** the same call succeeds once the index holds the pages

### Requirement: A decision's queue read holds up no other save

A read of the review queues for a decision, or for the acceptance of a relation suggestion by id, SHALL NOT run on the store thread. It SHALL run under the request's budget. When a part of the queues was not read, the service SHALL refuse with `REVIEW_QUEUES_WARMING` and `committed: false`. It SHALL answer `ITEM_NOT_FOUND` only after a complete read.

#### Scenario: Other saves do not wait for a queue read

- **WHEN** a decision needs a read of the review queues
- **THEN** the read runs outside the store thread

#### Scenario: The budget ends during the look-up

- **WHEN** the request's budget ends inside a review queue or between two queues
- **THEN** the decision is refused `REVIEW_QUEUES_WARMING` with `committed: false`

### Requirement: A decision holds only for the item that was found

The write SHALL check the item again before it commits, and SHALL refuse when the item changed after the look-up. A repeated call with the same idempotency key SHALL replay its stored outcome and look nothing up.

#### Scenario: The page changes between the look-up and the commit

- **WHEN** a save changes the item's page after the look-up and before the decision commits
- **THEN** the decision is refused and nothing is recorded

#### Scenario: A repeated call after the decision

- **WHEN** a call is repeated with its idempotency key after its item was decided and its page deleted
- **THEN** the stored outcome is returned and no queue is read

### Requirement: Every id that a review list gives can be decided

Each id that a review list gives SHALL bind to the item of that list. An item that no decision can take SHALL carry no id. The argument that takes an id SHALL also take the item's plain review reference. A caller from whom a page can be withheld SHALL be answered from the queues that it can read, and never from the stored entries. The answer for a withheld item SHALL equal the answer for an item that does not exist.

#### Scenario: An item of a family outside the default list

- **WHEN** a caller lists one family that the default list leaves out and decides an item by the id that this list gives
- **THEN** the decision applies to that item

#### Scenario: A plain review reference

- **WHEN** a caller gives the review reference of an item where an id is taken
- **THEN** the decision applies to that item

#### Scenario: A restricted caller names a withheld item

- **WHEN** a restricted caller names the id or the reference of an item whose page is withheld from it
- **THEN** the whole answer equals the answer for an item that does not exist
