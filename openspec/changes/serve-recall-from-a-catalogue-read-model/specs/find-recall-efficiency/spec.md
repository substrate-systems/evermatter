## ADDED Requirements

### Requirement: Recall reads a per-generation catalogue read model

The system SHALL be able to serve recall's admission, task entries, admitted ranking, carry, titles, method units and link adjacency from one catalogue read model. A request SHALL pin one generation at its start and read only that generation for its whole life. At a held generation, no request SHALL walk the whole catalogue or the whole admitted set in Python. The restricted rung's per-request projection is the one exception.

#### Scenario: A second request at one generation

- **WHEN** two requests from one caller run at the same generation
- **THEN** the second request makes no Python verdict call for an unchanged page and builds no statistics

#### Scenario: A request keeps its generation

- **WHEN** a write publishes a new generation while a request runs
- **THEN** every lane of that request reads the generation it pinned

### Requirement: A generation names every input that verdicts read

A generation SHALL name the store's canonical identity (`store_id` and `instance_id`), the store audit point, both catalogue journal positions and the newest `txns` row. No read model state SHALL key on a file-registry checkpoint. The follower SHALL read the moved collections from the `txns` rows, and the collection store's writer SHALL stay unchanged.

#### Scenario: A commit to one collection

- **WHEN** one collection commits and no catalogue page changes
- **THEN** the next generation differs from the last one
- **AND** the follower names that collection alone

#### Scenario: A replica adopted at the same head

- **WHEN** the store adopts a replica at the same head
- **THEN** the read model starts a new generation line with a bulk load
- **AND** requests serve from today's path until that load publishes

### Requirement: Page IDs survive saves

The read model SHALL give each path one interned ID within an ID epoch, and a save SHALL keep it. A delete SHALL tombstone the ID, and a rename SHALL delete the old path and add the new one. A compaction SHALL start when tombstones reach a quarter of the IDs. At half, the vault SHALL serve from today's path until the compaction publishes.

#### Scenario: A saved page keeps its ID

- **WHEN** a page is saved between two activations
- **THEN** its ID is unchanged
- **AND** the dense lane masks the same rows as today's path test

### Requirement: One follower keeps the read model current

One follower per vault SHALL read both change journals, the store audit log and the `txns` rows after each commit. It SHALL build the next generation from the changed pages, their dependants and the moved collections' pages only. It SHALL run at request priority, outside the bulk scope. It SHALL publish each generation by an immutable swap that shares every unchanged chunk, so no reader takes a lock or sees a partial generation.

#### Scenario: One page changes

- **WHEN** a commit changes one page
- **THEN** the follower re-decides that page and the entries that name it, under each live key
- **AND** the generation that requests pin stays whole until the swap

### Requirement: A bulk load covers what the journals cannot vouch for

When a journal or the audit log cannot vouch for the gap, or the canonical identity changes, the follower SHALL schedule a bulk load in the bulk scope. The bulk load SHALL pin one read snapshot of each catalogue, and status SHALL report its duration. Requests SHALL serve from today's path until the load publishes.

#### Scenario: The journal cannot vouch for the gap

- **WHEN** the follower finds that a journal no longer holds its position
- **THEN** it schedules a bulk load
- **AND** requests serve from today's path until the load publishes

### Requirement: Every admission leg has a key component

The read model SHALL keep its verdict bitmaps per generation under an admission key of one component per leg and the registry and overlay revisions. A leg that admits every page SHALL take a constant component. A store cut SHALL take its digest, its purpose and the component of the release behind it. The owner's marker-owned release filter SHALL take its request identity. A leg without a component SHALL take today's path, and status SHALL count it by reason.

#### Scenario: The owner activates

- **WHEN** the owner activates, searches, asks or carries at a held generation
- **THEN** the request reads the owner's key and falls back on no unkeyed leg

#### Scenario: A policy change

- **WHEN** the access policy changes between two requests
- **THEN** the second request decides every page once under the new key

### Requirement: Python decides every kept verdict

Python SHALL decide each bit with today's code. The follower SHALL re-decide a verdict when its page, a named ref or container parent, or a collection that its release record names moves. A verdict SHALL stay undecided when its record names held rows, derived positions, titles, views or files, or when it reads a session, a grant, a bridge or an unavailable store. Python SHALL decide undecided verdicts per request.

#### Scenario: A collection commit

- **WHEN** one collection commits between two requests
- **THEN** the follower re-decides only the pages whose release records name that collection, under each live key
- **AND** the second request reads verdicts equal to today's

### Requirement: The bitmaps are the published plan's only verdict store

When the read model serves, `_request_admitted_paths` SHALL read the key's bitmap and decide only its undecided pages. It SHALL keep no published verdict of its own and walk no candidate. The follower SHALL keep a page-local verdict only while the page's bytes match its row.

#### Scenario: A second search at one generation

- **WHEN** a caller searches twice at one generation
- **THEN** the second search decides no kept page and walks no candidate
- **AND** no published verdict is stored outside the read model

### Requirement: Ownership keys on the declaration revisions

The read model SHALL key each page's owner collection on the declaration revisions: each collection's ID, manifest path, source path, layout and manifest hash. A changed declaration SHALL re-decide only the pages in its old and new regions. No state SHALL key on the ownership generation alone.

#### Scenario: A manifest moves its source

- **WHEN** a manifest commit changes a collection's source path
- **THEN** the follower re-decides the pages of the old and new regions alone

### Requirement: The postings engine ranks admitted callers as today

The engine's candidates SHALL equal the FTS5 match rows that today's admitted ranking keeps. Its scores SHALL equal that ranking's within a relative difference of 1e-9, with ties ordered by path. A rung that ranks with FTS5 `bm25()` SHALL keep its MATCH. These rungs are the page-text catalogue rung and the method-unit search's ranked catalogue statement.

#### Scenario: A restricted search ranks the same

- **WHEN** a restricted caller searches with the switch off and then on, at one generation
- **THEN** both runs return the same paths in the same order
- **AND** each score differs by at most the parity bound

#### Scenario: A withheld page moves no score

- **WHEN** the engine ranks for a caller from whom a page is withheld
- **THEN** that page is neither returned nor counted in any Okapi figure

### Requirement: The follower updates ranking statistics per changed term

The engine SHALL keep the Okapi statistics per generation and admission key. The follower SHALL update them per commit with work bounded by the changed pages' terms plus the key's distinct document frequencies. The idf floor SHALL be an exact sum over a histogram of document frequencies.

#### Scenario: One page changes its terms

- **WHEN** a commit changes one page
- **THEN** the follower updates only that page's terms under each live key

### Requirement: The vocabulary delta caches its session-independent additions

The vocabulary delta SHALL cache its additions before the session's acknowledged stamp filters them. The key SHALL hold the caller's leg components, the policy and tombstone plane, the window's first day and each registry's effective digest. An entry SHALL serve only while each registry's kept versions are unchanged. The key SHALL NOT hold the generation.

#### Scenario: Two sessions share the additions

- **WHEN** two sessions of one caller activate with an unrelated save between them
- **THEN** the history is read once
- **AND** each session receives the rows that today's path gives it

### Requirement: The skills listing caches its session-independent block

The skills listing SHALL cache its candidates, unit verdicts and block before the known generation applies. The key SHALL hold the caller's leg components, purpose, restriction, native skills, conventions revision and membership inputs. An entry SHALL serve only while the listing position, pending set, linked pages and listed collections are unchanged. The key SHALL NOT hold the generation. The released projection SHALL NOT be cached.

#### Scenario: A second turn reuses the listing

- **WHEN** a caller activates two turns with an unrelated save between them
- **THEN** the second turn decides no skill unit again

### Requirement: The read model stays within a memory bound

The read model SHALL count the bytes of each structure it holds. One cap SHALL bound each vault, and one cap SHALL bound every vault in the process. Past the vault cap, it SHALL evict keys and then serve the vault from today's path. Past the process cap, it SHALL evict the least recently used vault. Status SHALL report bytes and each eviction with its reason.

#### Scenario: The process cap is reached

- **WHEN** a second vault's read model would pass the process cap
- **THEN** the least recently used vault's read model is evicted
- **AND** that vault serves today's answer until its next bulk load

### Requirement: The Python read model holds no full postings

The Python read model SHALL hold postings only for queried terms, within today's slot bound. Only the Rust core SHALL hold full postings.

#### Scenario: A large vault on the Python read model

- **WHEN** a vault's postings exceed the slot bound and the module is missing
- **THEN** the Python read model reads the unkept terms from FTS5 as today

### Requirement: A switch and a fallback govern the read model

`EVERMATTER_READ_MODEL` SHALL take `off`, `python`, `native` or `parity`, and SHALL default to `off` until a bar passes. A file-mode vault, a generation mismatch, an engine error, an unkeyed leg, a passed vault cap, an evicted vault or the tombstone bound SHALL serve the request from today's path. A missing module SHALL serve from the Python read model. Status SHALL count each fallback by reason.

#### Scenario: A generation mismatch

- **WHEN** a request finds a position newer than the newest published generation
- **THEN** today's path serves the request with today's answer
- **AND** status counts one mismatch fallback

### Requirement: Parity compares the read model with today's path

In `parity`, the read model and today's path SHALL both run, and today's answer SHALL serve. Each difference SHALL be recorded with its lane and differing pairs, without page text.

#### Scenario: A difference in parity

- **WHEN** the read model and today's path disagree on one lead
- **THEN** today's lead serves
- **AND** the parity record names the lane and the pair

### Requirement: The read model ships on only after the outcome bar passes

A switch value SHALL become the default only after the private load sweep passes the bar against `off` on one build that carries the governance batch. The bar SHALL require lower activation wall p50 and p95, and no higher search and ask_memory wall p50 and p95. It SHALL require a lower `lexical.query` span wall for search and ask_memory and no higher no-lead or empty-result rate. It SHALL require zero parity differences and a capped fallback share.

#### Scenario: The bar fails

- **WHEN** one condition of the bar fails
- **THEN** the default stays at the last value that passed
- **AND** the change records which condition failed and which spans held the time

### Requirement: The load sweep runs every recall path at once

The sweep SHALL run two `activate_context` lanes, a search lane, an ask_memory lane and a writer at a live-like rate, all at once. It SHALL report body and process CPU, voluntary context switches and resident memory per vault, and these SHALL NOT gate. `native` SHALL also beat `python` on activation wall p95.

#### Scenario: A sweep run

- **WHEN** the sweep runs one arm
- **THEN** all four recall lanes and the writer run in the same window
