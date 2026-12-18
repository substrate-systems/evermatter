## ADDED Requirements

### Requirement: A separate process serves the resident search indexes of a rust vault

For each vault whose read engine resolves to `rust`, a read-core child process that the managed serving process supervises SHALL hold the vault's resident vector chunk matrix, semantic-unit matrix, admitted lexical postings and statistics, and CLIP matrix. The serving process SHALL NOT hold a resident copy of those indexes for that vault, and its whole-index load paths SHALL refuse for it. The child SHALL start only when at least one vault resolves to `rust`.

#### Scenario: A rust vault keeps one resident copy

- **WHEN** a vault on `rust` serves find and activation after its vector feed completes
- **THEN** the core holds the vault's vector, unit, lexical and CLIP indexes, and the serving process holds none of them

#### Scenario: A missed reader fails instead of loading a second copy

- **WHEN** code in the serving process calls a whole-index load path for a vault on `rust`
- **THEN** the call raises, and no resident copy is built

#### Scenario: No rust vault, no child

- **WHEN** every vault on the service resolves to `python`
- **THEN** no read-core process runs, and every read takes today's Python path unchanged

### Requirement: The serving process feeds the core, and the core opens no database file

The core SHALL open no database file. The serving process SHALL feed it vector rows from today's cache-maintenance reads, and stemmed texts on request, in bounded frames off the request path. A change larger than one frame SHALL be staged under its own stage id and applied atomically. The core SHALL apply a vector patch only when it continues the token that the core holds, and otherwise SHALL reply `stale_base`.

#### Scenario: A sidecar is rebuilt

- **WHEN** a vault's embedding sidecar is rebuilt and replaced while the vault is on `rust`
- **THEN** the core keeps no handle on the old file, and the feeder sends the rebuilt rows

### Requirement: The core never changes what a caller sees

The core SHALL hold no admission logic. The serving process SHALL decide the admitted set and send its content digest, and the full set only when the core does not hold that digest. The core SHALL compute statistics and rank over the admitted set only. It SHALL filter vector, unit and CLIP search by the allowed, withheld, cut and stale sets that Python sends.

#### Scenario: Both engines return the same lexical result

- **WHEN** the same lexical request at the same snapshot runs on `python` and on `rust`, for an owner or a restricted caller, with tombstones, Records, released cuts or withheld rows present
- **THEN** both return the same candidates, scores, order and incomplete flags

#### Scenario: Vector results agree within the stated tolerance

- **WHEN** the same vector request runs on both engines
- **THEN** the scores agree within `1e-5`, the order agrees outside ties within `1e-5`, and a threshold flips only for a score within `1e-5` of it

#### Scenario: A withheld page never moves a rust score

- **WHEN** a restricted caller ranks on `rust` while a page it may not see matches the query
- **THEN** the page is neither returned nor counted in any statistic that orders the result

### Requirement: Python decides every candidate that the core returns

Python SHALL decide every candidate that the core returns again, through the same admission and receipt path as the Python engine, before it releases anything. It SHALL count any candidate that this decision rejects. Registry behaviours, roles and learned cues SHALL cross as request data.

#### Scenario: The core proposes nothing that admission rejects

- **WHEN** the differential test runs its restricted and owner requests on `rust`
- **THEN** Python's second decision rejects no candidate that the core returned

### Requirement: The canary run reaches the core

The governance kernel's canary run and the read-surface equality checks SHALL also run with the read engine forced to `rust` in a managed runtime. They SHALL assert that the core served every command read that touches an index.

#### Scenario: The canary runs on the rust engine

- **WHEN** the canary run executes with the read engine forced to `rust`
- **THEN** it fails if any surface command returns a withheld page to a filtering caller

### Requirement: A lexical read can only be served at the caller's snapshot

A lexical statistics entry on `rust` SHALL be keyed by the fingerprint of the admitted rows' paths and identities at the caller's pinned snapshot, and by a digest of the row attributes that the identity does not cover. The core SHALL serve a lexical read only from an entry under both keys. When it lacks the entry, it SHALL ask Python for the rows instead of serving another snapshot.

#### Scenario: A commit lands during a request

- **WHEN** a page changes after a request pinned its snapshot and before the core answers
- **THEN** the core ranks with the page as it stood at the pinned snapshot

#### Scenario: A cold core

- **WHEN** a lexical request reaches a core that holds no entry or text for the vault
- **THEN** Python sends the admitted rows and the missing texts, and the request is served with today's result

### Requirement: Page term counts are keyed by path and identity

The core SHALL keep page term counts by page path and identity together. When it lacks a page's text, it SHALL ask Python for it. Python SHALL send each text with the identity read in the same snapshot.

#### Scenario: Two pages share their bytes

- **WHEN** two pages at different paths have the same content hash
- **THEN** the core keeps separate term counts for each path, and each page ranks on its own text

### Requirement: No rust read waits for a load, and an unread index stays visible

A vector or CLIP read on `rust` SHALL be served from the token that the core holds. It SHALL mask lagging paths only within today's catch-up bounds. A unit read SHALL be served only when the core holds Python's exact read token. Otherwise the lane SHALL report `cold` or `lagging` while a background feed fills the index. A sweep that cannot read SHALL report `not_checked` with a reason, never an empty result.

#### Scenario: A cold CLIP index on rust

- **WHEN** a find runs on `rust` before the vault's CLIP index has been fed
- **THEN** the CLIP lane reports itself cold, and the other lanes answer
- **AND** no load runs on the request thread

#### Scenario: Audit on a cold core

- **WHEN** audit's contradiction sweep runs on a `rust` vault whose vector index the core has not filled
- **THEN** audit reports the sweep as not checked, not as finding no contradictions

### Requirement: Request reads run ahead of worker reads, and worker reads still progress

The core SHALL run a queued request read before a queued worker read. A worker read that has waited 2 seconds SHALL run at the next free pool thread. Staged feeds SHALL be assembled off the threads that serve reads.

#### Scenario: A background pass and a request read at once

- **WHEN** the derived drain's advisory and an activation both wait in the core's queues
- **THEN** the activation's read runs first, and under continuous request load the advisory starts on the first pool thread that becomes free after it has waited 2 seconds

### Requirement: Core failures degrade visibly

A reply that misses its stage deadline SHALL degrade that stage as a budget skip does. These SHALL count as faults:
- an exit;
- a protocol error;
- a failed handshake;
- an unanswered ping, which the core answers whatever its load;
- a pool that, by the core's own report in its ping reply, has completed no read for 30 seconds while reads are queued.

A missed deadline SHALL NOT count as a fault.

The supervisor SHALL restart the core with capped backoff after a fault.

#### Scenario: The core wedges under load

- **WHEN** the core stops answering pings while requests keep arriving
- **THEN** the supervisor kills and restarts it, and the index stages report degraded until it is fed again

### Requirement: Repeated faults fall back cold to Python

Three faults within 10 minutes SHALL switch the affected vaults to the Python read path until the setting is written again or the service restarts. On a switch, the core SHALL drop the vault before Python loads its indexes.

#### Scenario: The core crashes repeatedly

- **WHEN** the core exits three times within 10 minutes
- **THEN** status reports the vault on `python` with the reason `faults`, and reads take the Python path

### Requirement: Status names the read engine

Status SHALL show, for each vault, the read-engine setting, the engine in use, any fallback reason, and recent faults and restarts. For each index it SHALL show what the core holds and its lag or cache figures. A value the service cannot read SHALL show as unknown, never as zero.

#### Scenario: The owner checks status during a fallback

- **WHEN** a vault set to `rust` serves on `python` after repeated faults
- **THEN** `evermatter status` shows the setting `rust`, the engine `python` and the reason

### Requirement: The read engine is a per-vault setting that only the managed service honours

The machine config SHALL hold the read engine per vault, keyed by the vault's state key, with `python` as the default. An invalid value SHALL read as `python`, with a reason in status. Only the managed serving process SHALL honour `rust`, and a one-shot command SHALL read through the Python path. A change SHALL take effect without a service restart. Switching a vault back to `python` SHALL need no data conversion.

#### Scenario: A one-shot find on a rust vault

- **WHEN** the owner runs a one-shot CLI find on a vault set to `rust`
- **THEN** the command reads through the Python path, starts no core, and returns today's result

#### Scenario: Switching back

- **WHEN** the owner sets a vault from `rust` to `python`
- **THEN** the core drops the vault, and the next reads take the Python path with today's results
