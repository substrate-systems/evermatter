## ADDED Requirements

### Requirement: Each page of a store-mode vault has one builder of its vectors

In store mode the re-embed job SHALL plan no initial build of a second sidecar, as an exception to the build beside the serving sidecar. The store's vector drain SHALL embed each page that the store owns into the serving sidecar. The job SHALL embed every other eligible file into that sidecar at each start, and that pass SHALL neither encode nor remove a page that the store owns.

#### Scenario: A restored store-mode vault is embedded once

- **WHEN** a store-mode vault starts with no sidecar, or with one that the drain has already filled, and no active pointer is published
- **THEN** each page is encoded once into the serving sidecar, and no second sidecar appears

#### Scenario: A file outside the store gets its vectors

- **WHEN** a restored store-mode vault holds an eligible file that the store does not own, such as a collection's manifest
- **THEN** the job embeds that file, and the rows that the drain wrote stay as they are

### Requirement: A store-mode vault that changes its model keeps a whole sidecar until the cutover

In store mode a build for another model's vectors SHALL cover every eligible page before its cutover, the store's pages included. After the cutover the drain SHALL compare every stored page with the new sidecar, and recall SHALL be marked until it has, as an exception to the rule that a cutover ends the mark. As an exception to the pass over every page's mtime, the job SHALL remove the old sidecar after its pass over the files outside the store.

#### Scenario: A store-mode vault moves to another model

- **WHEN** the recall model of a store-mode vault with a complete sidecar changes
- **THEN** the old sidecar serves until the new one covers every page, and recall is marked after the cutover until the drain has compared the stored pages

### Requirement: Recall marks a store-mode vault that its vectors cover only in part

In store mode a response of the vector lane SHALL add `embeddings` to `warming.components` until the drain has compared every stored page once and the job has embedded the files outside the store. Recall SHALL be marked again while the drain owes more pages than one retry turn takes; a page parked as too large to prepare is not counted. No request SHALL walk the vault for the mark. An unreadable store or mode SHALL count as not covered.

#### Scenario: Recall says that a store-mode vault is partly covered

- **WHEN** the drain has embedded some pages of a restored store-mode vault and has not compared them all
- **THEN** a vector or hybrid recall answers with the embedded pages and lists `embeddings` in `warming.components`, and stops doing so when both builders are done

#### Scenario: Many pages fail to embed

- **WHEN** the drain's first pass ends and more pages are owed than one retry turn takes
- **THEN** recall keeps the mark until the retries bring the number down

### Requirement: The state of the recall job decides the mark for files outside the store

In store mode a job that failed SHALL keep the mark until a later start has embedded the files outside the store. A job that is switched off SHALL NOT keep it, because nothing would ever embed those files.

#### Scenario: The job fails

- **WHEN** the drain has compared every stored page and the job stops on an error before its pass ends
- **THEN** recall keeps the mark, the runtime status reports the job as failed, and the next start retries the pass

#### Scenario: The job is switched off

- **WHEN** the drain has compared every stored page and `EXOMEM_RECALL_REEMBED=off` is set
- **THEN** recall carries no mark, and the files outside the store have no vectors

### Requirement: In file mode the recall job leaves a page to the live queue that owes it

In file mode, while the serving sidecar holds the build's own vector space, the re-embed job SHALL NOT encode a page that the live semantic queue owes. The queue owes a page that has a runnable semantic receipt or an unfinished embeddings component of an active batch. The job SHALL copy the page's vectors once they are published. A receipt that waits for a changed input or policy SHALL NOT count as owed.

A build for another vector space SHALL encode every eligible page.

#### Scenario: A service restarts in the middle of a large import

- **WHEN** a file-mode vault starts with no active pointer and the live queue still owes most of its pages
- **THEN** the job encodes only the pages that the queue does not owe, copies the published vectors of the others, and publishes the pointer when both are covered
- **AND** no distinct text of an unchanged page is encoded twice, except for a batch that was in flight when its page was saved

#### Scenario: A page has no receipt

- **WHEN** a page was copied into the vault with no save, and the live queue is busy
- **THEN** the job encodes that page without waiting for the queue

#### Scenario: The model changes during an import

- **WHEN** the serving sidecar holds another model's vectors and the live queue owes pages
- **THEN** the job encodes every eligible page for the new model

### Requirement: In file mode the cutover waits for the pages that the live queue owes

The cutover SHALL wait while the live semantic queue owes more pages than one batch of the re-embed job. Recall SHALL stay marked and answer from both sidecars meanwhile. A receipt that waits for a changed input or policy SHALL NOT hold back the cutover.

#### Scenario: The live queue refused a page

- **WHEN** a page's receipt waits for a changed input or policy
- **THEN** the page does not hold back the cutover

#### Scenario: The queue still owes most pages

- **WHEN** the job has covered every page that the queue does not owe, and the queue owes more than one batch
- **THEN** the pointer stays unpublished, and recall answers from both sidecars and says that it is incomplete
