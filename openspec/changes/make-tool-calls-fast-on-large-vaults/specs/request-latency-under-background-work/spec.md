## ADDED Requirements

### Requirement: Read tools report against their observed bars

The request latency contract SHALL hold per-span CPU budgets for the hot read spans and a threshold for `activation-observed`. A span's budget SHALL hold the total CPU of all spans of that name within one call. The latency watch SHALL report each read tool's observed percentiles against `watch-ordinary`, `watch-deep` or `activation-observed`, and each hot span's per-call CPU against its budget, for every door that serves the read tools.

#### Scenario: A read runs while background work runs

- **WHEN** a read tool answers on a service whose background work is running
- **THEN** the call ledger records the call's wall time, its own CPU and its waits
- **AND** the latency watch compares the tool's percentiles with its bar and each hot span's per-call CPU with its budget, and names a miss

### Requirement: The store thread does not wait for a resolver build

A store-thread commit hook SHALL wait for the resolver lock only up to a short bound, then leave the recall resolver for its next reader.

#### Scenario: A resolver rebuild holds the lock when a save commits

- **WHEN** a save commits while another thread holds the resolver lock for a whole-vault build
- **THEN** the store thread's commit hook returns once the short bound passes
- **AND** the next save on the store thread does not wait for the resolver rebuild

#### Scenario: A reader holds the resolver lock briefly when a save commits

- **WHEN** a save commits while a reader holds the resolver lock for less than the bound
- **THEN** the store thread's commit hook moves the resident resolver
- **AND** the next reader gets a resolver that holds the saved page without a whole-vault rebuild

### Requirement: A commit hook does not wait for the corpus lock

A commit hook SHALL NOT wait for the corpus lock. With the write worker on, nor SHALL any advance of the resident corpus on the store thread. When another thread replaces the corpus while a hook derives, the hook SHALL derive again from the newer corpus, up to a fixed number of attempts. A reader SHALL NOT replace the corpus with one at an older store point, or answer from one that another thread put in its place without proving it.

#### Scenario: Another thread holds the corpus lock when a save commits

- **GIVEN** a resident corpus that a page delta can advance
- **WHEN** a save commits while another thread holds the corpus lock
- **THEN** the commit hook returns without waiting for that thread
- **AND** a consumer that only borrows the resident corpus gets the saved page

#### Scenario: Another thread replaces the corpus while a hook derives

- **WHEN** another thread publishes a corpus while a commit's hook derives its pages
- **THEN** the resident corpus holds the commit's pages and the refreshed files that the store does not own

#### Scenario: A save commits while the first corpus is built

- **GIVEN** the write worker is on
- **WHEN** a save commits while a build that found no resident corpus runs
- **THEN** the corpus that the build publishes advances to hold the saved page

### Requirement: A save lets the writer reuse current resolver maps

On a store-mode miss without a required checkpoint, the writer's shared resolver SHALL reuse resident maps only after proving currency. The proof SHALL cover the store snapshot, corpus configuration, and Markdown files the store does not own. If the proof fails and the cache still misses, the resolver SHALL rebuild. The reused maps SHALL equal a full build from the same inputs.

#### Scenario: A writer asks for the resolver after a save

- **WHEN** a save commits and the store thread advances the resident corpus
- **AND** a writer requests the shared resolver at that revision without requiring a checkpoint
- **THEN** the resolver includes the saved page without reading every page again

### Requirement: The sweep re-reads only what moved

The sweep SHALL skip opening a file only when the walk reliably matches its last held version. Both modification and change time SHALL predate the hash by more than the settling window. The sweep SHALL check every path against known hashes and held deletes. It SHALL hash every file at least once a day.

#### Scenario: Creation time cannot reveal an edit

- **WHEN** the walk reports creation time in place of change time
- **THEN** the sweep opens the file on every pass
- **AND** an ordinary pass reuses a binary's hash only when its open handle confirms the recorded version

#### Scenario: An unchanged page is not opened

- **WHEN** a sweep walks a page whose stat matches its recorded version
- **THEN** the sweep does not open the page
- **AND** a stored change or a held delete for that path is still found

#### Scenario: A write in the same clock tick as the hash is not trusted

- **WHEN** a page is written in the same clock tick as the sweep hashes it, and its size does not change
- **THEN** the sweep records no version for it
- **AND** the next pass opens and hashes it again

#### Scenario: An edit that keeps every field is caught by the daily pass

- **WHEN** a page's bytes change while every field of its version stays the same
- **THEN** the next daily full-hash pass settles the difference

### Requirement: A busy boundary does not end a sweep's follow-up

A busy vault boundary in the sweep's media recovery SHALL leave that step's work for its next run, and SHALL NOT stop the pass's import follow-up, comparison finish, census or binding recovery.

#### Scenario: A maintenance job holds the boundary at the end of a sweep

- **WHEN** the sweep's media recovery meets a busy boundary
- **THEN** the pass completes its follow-up
- **AND** the media recovery runs again on a later pass

### Requirement: The catalogue advance folds only the changed pages

In store mode, the vault's background job SHALL fold logged changes, including moves and deletes, and refresh membership on graph changes. It SHALL publish the audit point after committing the rows. It SHALL fold the whole vault and log why if the log is incomplete or over limit, tags are missing, or the registry, overlay, policy or store lineage changes.

#### Scenario: A request holds an older snapshot

- **WHEN** a request detects a stale store catalogue and another write has already advanced the store past its snapshot
- **THEN** the request reports lag and leaves the fold to the background job
- **AND** the job reads the newer write from its own snapshot

#### Scenario: A relationship changes without a page edit

- **WHEN** a commit adds a membership relationship without editing either page
- **THEN** the next background fold reflects the new membership without a whole-vault fold

#### Scenario: A page is deleted

- **WHEN** a page is deleted after the catalogue's last fold
- **THEN** the next advance removes the page from the catalogue without a whole-vault fold

#### Scenario: The policy changes

- **WHEN** the governance policy changes after the catalogue's last fold
- **THEN** the next advance folds the whole vault and logs that the policy changed
