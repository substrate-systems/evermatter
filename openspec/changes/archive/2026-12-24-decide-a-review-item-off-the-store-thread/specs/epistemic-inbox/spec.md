# epistemic-inbox delta

## MODIFIED Requirements

### Requirement: A decision knows the review items of pages saved a moment ago

For a caller from whom nothing is withheld, a decision by id SHALL first use a stored due-state entry that the item's page still yields, also while the index is behind. For any other id the service SHALL check a limited number of pages committed after the point that the index covers, then read the review queues. When the index is behind and that read finds no item, the service SHALL refuse with `REVIEW_QUEUES_WARMING`.

#### Scenario: The item of a page that was saved a moment ago

- **WHEN** a save returns a new review question and the caller dismisses it by its id before the background index holds the page
- **THEN** the decision is saved and no review queue is read

#### Scenario: The page changed or was deleted

- **WHEN** the page of the named item changed so that its item has another fingerprint
- **THEN** the decision is refused `STALE_ITEM` with the current id
- **AND** when the page was deleted instead, the decision is refused `ITEM_NOT_FOUND`

#### Scenario: Too many pages are newer than the index

- **WHEN** more pages than the limit were committed after the covered point, or the index covers no point
- **THEN** an id whose stored entry the page still yields is decided at once
- **AND** an id that only a review queue holds is decided after that queue was read
- **AND** an id that neither holds is refused `REVIEW_QUEUES_WARMING` with `committed: false`

#### Scenario: Several decisions follow several saves

- **WHEN** a second decision needs a page that an earlier decision already checked at the same version
- **THEN** that page is not checked again, and no such check runs on the store thread

### Requirement: A decision's queue read holds up no other save

A look-up for a triage decision, or for the acceptance of a relation suggestion, SHALL run outside a store-mode vault's store thread, under the request's budget. Small queues SHALL be read before a whole-vault pass, which one look-up per vault SHALL run at a time. When a part was not read or is old, and the rest does not hold the item, the service SHALL refuse with `REVIEW_QUEUES_WARMING` and `committed: false`, and say what helps. It SHALL answer `ITEM_NOT_FOUND` only after a complete read.

#### Scenario: Other saves do not wait for a queue read

- **WHEN** a triage decision needs a read of the review queues
- **THEN** the read runs outside the store thread

#### Scenario: Other saves do not wait for the acceptance of a relation suggestion

- **WHEN** a call accepts a relation suggestion by its id or reference, and names no page
- **THEN** the list is read before the write is sent, and another save finishes during that read
- **AND** the write checks that one suggestion again on its own page

#### Scenario: The suggestion is no longer there

- **WHEN** the suggestion's page changes between the look-up and the write, or no complete list holds the named id
- **THEN** the acceptance is refused with `committed: false` and nothing is saved

#### Scenario: The budget ends during the look-up

- **WHEN** the request's budget ends inside a review queue or between two queues
- **THEN** the decision is refused `REVIEW_QUEUES_WARMING` with `committed: false`, and that refusal is recorded

#### Scenario: A whole-vault pass takes the whole budget

- **WHEN** a decision names an item of a small queue on a vault whose audit takes longer than the budget
- **THEN** the decision binds that item

#### Scenario: A file-mode vault keeps a collection in the store

- **WHEN** an episode writes that collection and accepts a relation suggestion in one call
- **THEN** both steps finish, and the list may be read on the store thread

#### Scenario: A part of the list holds the item

- **WHEN** the budget cuts the list of relation suggestions, or another save lands while it is read, and the part that was read holds the named suggestion
- **THEN** the decision goes on, and the write checks that suggestion again on its own page

#### Scenario: A list is longer than one read

- **WHEN** the list of relation suggestions is cut and a decision names an id that no queue shows
- **THEN** the decision is refused `REVIEW_QUEUES_WARMING`, and the refusal says that a retry alone does not help

### Requirement: A decision holds only for the item that was found

The write SHALL check the item again before it commits, and SHALL refuse when the item changed after the look-up. It SHALL answer as for a missing item when the caller may no longer see a page of the item. What the look-up found SHALL hold for each attempt of the same call. A repeated call with the same idempotency key SHALL replay its stored outcome and look nothing up.

#### Scenario: The page changes between the look-up and the commit

- **WHEN** a save changes the item's page after the look-up and before the decision commits
- **THEN** the decision is refused and nothing is recorded

#### Scenario: The page is withheld between the look-up and the commit

- **WHEN** a release rule withholds the item's page from the caller after the look-up
- **THEN** the whole answer equals the answer for an item that does not exist, and nothing is recorded

#### Scenario: The store is busy after the look-up

- **WHEN** the save waits for its turn again after its item was found
- **THEN** the queues are not read a second time

#### Scenario: A repeated call after the decision

- **WHEN** a call is repeated with its idempotency key after its item was decided and its page deleted
- **THEN** the stored outcome is returned and no queue is read

### Requirement: Every id that a review list gives can be decided

An id from the default list or from the list of one family SHALL bind to the item of that list. The item of one family SHALL leave the other families of its page open. An item that no decision can take SHALL carry no id. The argument that takes an id SHALL also take a plain review reference. A caller from whom a page can be withheld SHALL be answered only from the queues that it can read, and the answer for a withheld item SHALL equal the answer for an item that does not exist.

#### Scenario: An item of a family outside the default list

- **WHEN** a caller lists one family that the default list leaves out and decides an item by the id that this list gives
- **THEN** the decision applies to that item

#### Scenario: Two families share one page

- **WHEN** the default list shows one family of a page, another family of that page is not shown, and the caller dismisses the item
- **THEN** the other family stays open, by id and by reference with the fingerprint alike

#### Scenario: A plain review reference

- **WHEN** a caller gives the review reference of an item where an id is taken
- **THEN** the decision applies to that item

#### Scenario: A restricted caller names a withheld item

- **WHEN** a restricted caller names the id or the reference of an item whose page is withheld from it
- **THEN** the whole answer equals the answer for an item that does not exist
