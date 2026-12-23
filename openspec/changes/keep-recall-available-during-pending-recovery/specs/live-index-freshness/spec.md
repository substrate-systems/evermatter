## ADDED Requirements

### Requirement: A catch-up keeps the progress that each complete round proved

When a lexical catch-up runs out of steps, a page SHALL count as proven for a round's target checkpoint when a committed step applied the page and no event touched it between the start of that step and the moment the round read its target. A later event SHALL NOT remove that proof. A page that an event touched between its step and the target SHALL NOT count as proven by that step.

#### Scenario: An import rewrites a shared page after a quiet round

- **WHEN** a step applied a shared page, a later round was complete without it, and an import rewrites the page before the catch-up records its progress
- **THEN** the catch-up records the checkpoint of that complete round
- **AND** the worker queues a lag-only catch-up for the rewrite and runs no whole-catalogue pass

#### Scenario: A page changed before the target

- **WHEN** a page changed after the step that applied it and before the round read its target, and no later step applied it again
- **THEN** the catch-up records no checkpoint at or after that change while the row holds the older text

#### Scenario: One page changes during each step

- **WHEN** a page changes during each step that holds it, so that no round is complete
- **THEN** the catch-up declines as outpaced and the whole-catalogue pass runs
- **AND** the finish line names why the scope stayed frozen, with counts and without a path

### Requirement: Rows stay writable and searchable while the stored checkpoint stands still

A whole-catalogue pass SHALL leave the serving catalogue in use until it publishes, and bounded row writes to it SHALL continue whenever the publication barrier is free. Ordinary recall SHALL serve a committed row also when the stored checkpoint is older than that row. Filing SHALL try to write the row of each page that it filed itself, before it leaves the page to the repair worker.

#### Scenario: A page is filed while the whole catalogue is built again

- **WHEN** an import files a page while a whole-catalogue pass runs and the stored checkpoint does not move
- **THEN** a search for a word that only that page holds returns it before the pass ends
- **AND** the page is still found after the pass, whether the pass published or declined
