## ADDED Requirements

### Requirement: A save reply carries the projection state of its page files in its diagnostics

In a store-mode vault, a committed save's reply and each later receipt lookup SHALL read `projection` for the written paths when they render, from each path's projection queue row and the hold table: `projected`, `pending` with the age of its `queued_at`, `held` or `unknown`. `projection` SHALL go in the diagnostics part beside `derived_sync`. The stored terminal SHALL NOT freeze it, and the reply SHALL NOT lead with it.

#### Scenario: A save while the projector is busy keeps its outcome sentence

- **GIVEN** a store-mode vault whose projector cannot run a pass
- **WHEN** an agent saves a new paragraph to a page
- **THEN** `user_summary` is the canonical outcome sentence, a verb, the path and the store name, and holds no projection words
- **AND** the diagnostics say `projection` is `pending`, with an age under the projection grace, and that the page file catches up shortly
- **AND** the page's Markdown file does not hold the paragraph yet
- **AND** `read_page` returns the page with the paragraph

#### Scenario: One projector pass brings the file up to the save

- **GIVEN** the save above, with its projection pending
- **WHEN** the projector runs one pass
- **THEN** the page's Markdown file holds the paragraph
- **AND** a lookup of the save's receipt says `projection` is `projected`

#### Scenario: A long wait says how long, not shortly

- **GIVEN** a save whose projection queue row is older than the projection grace
- **WHEN** a lookup of its receipt renders
- **THEN** the diagnostics say how long the page file has waited
- **AND** they do not say that it catches up shortly

#### Scenario: An unreadable queue is unknown, not projected

- **GIVEN** a store-mode vault whose projection queue cannot be read when the reply renders
- **WHEN** a save commits
- **THEN** the diagnostics say `projection` is `unknown`, never `projected`

#### Scenario: A file-mode vault carries no projection state

- **GIVEN** a vault whose Markdown files are the store
- **WHEN** a save commits
- **THEN** the reply carries no `projection` field

### Requirement: A held page file is a blocker and the tool text says how to confirm a save

When `projection` reads `held`, `user_summary` SHALL add one plain blocker sentence: the page file was changed outside Evermatter and differs from the save until a person picks `keep-store`, which keeps this save, or `keep-mine`, which replaces it with the file, through the `held-resolve` call as the surface spells it. A pending projection SHALL say it catches up shortly only within `PROJECTION_GRACE_SECONDS`. The save tools' text SHALL say once to confirm a save with `read_page`.

#### Scenario: A held page file is stated plainly

- **GIVEN** a store-mode vault where a person changed a page's file outside Evermatter, so the projector holds that path
- **WHEN** an agent saves to the page
- **THEN** `user_summary` holds the outcome sentence and one plain sentence that the page file and the save differ
- **AND** the reply does not say that the file catches up

#### Scenario: The blocker names the choice that drops the save

- **GIVEN** a store-mode vault whose projector holds a page file that a person changed outside Evermatter
- **WHEN** an agent saves to the page
- **THEN** the blocker sentence says that `keep-store` keeps this save
- **AND** it says that `keep-mine` replaces this save with the person's file
- **AND** it names the `held-resolve` call, spelled for the surface that serves the reply

#### Scenario: A queued save tells of a hold on its receipt lookup

- **GIVEN** a store-mode vault whose projector holds a page file that a person changed outside Evermatter
- **WHEN** a save to that page queues and its replay commits
- **THEN** the replay stores its reply with no projection state, so no reply that the intake stores names the hold
- **AND** a lookup of the save's receipt adds the blocker sentence to its `user_summary`

#### Scenario: The confirmation rule lives in the tool text only

- **WHEN** a client reads the tool text of a save tool
- **THEN** it says once to confirm a save with `read_page`, not by reading the file, searching or comparing hashes
- **AND** no save reply repeats that rule
