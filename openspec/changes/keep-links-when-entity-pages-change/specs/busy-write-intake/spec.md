## ADDED Requirements

### Requirement: An untyped link to a page that exists is refused before queueing

Before a `create_note` or `edit_note` save queues, the intake SHALL refuse it when it adds a plain link or a generic relation whose target resolves for the writer, with the code and options its commit gives.
It SHALL judge only edges the save adds, and only from an already warm corpus and link resolver, within the declared check's budget.
A target that does not resolve, a cold corpus or resolver, or a spent budget SHALL leave the save queued for its replay to judge.

#### Scenario: A busy save's plain link to an existing page is refused
- **WHEN** a busy `create_note` adds `- links_to [[Hub]]` under `## Relations` and the page Hub exists
- **THEN** the call is refused with `PLAIN_LINK_REFUSED` and its options, and nothing queues

#### Scenario: A forward link still queues
- **WHEN** a busy `create_note` adds a plain link to a page that does not exist yet
- **THEN** the save queues

#### Scenario: An edit that keeps an existing plain link queues
- **WHEN** a busy `edit_note` changes a page that already holds a plain link and adds none
- **THEN** the save queues
