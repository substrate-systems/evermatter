## ADDED Requirements

### Requirement: A supervised Rust child serves a rust operation end to end

For each operation whose read engine resolves to `rust` for a vault, a read child that the managed serving process supervises SHALL serve the operation from the turn to the packet. Python SHALL send the turn, the caller's binding and purpose, and the encoder's query vectors in the request frame. The child SHALL read every other input from the store. The child SHALL start only when at least one vault resolves to a Rust engine.

#### Scenario: Owner activation on rust

- **WHEN** the owner calls activation on a vault whose activation engine is `rust`
- **THEN** the child assembles the packet from the store, and Python's only work on the request is framing, the encoder, the backstop, the writes from the child's intents and the MCP surface

#### Scenario: No rust vault, no child

- **WHEN** every vault on the service resolves to `python`
- **THEN** no read child runs, and every read takes today's Python path unchanged

### Requirement: The child reads the store read-only and never holds a checkpoint open

The child SHALL open each store file with a read-only connection that is also `query_only`. It SHALL read each request in one transaction, and SHALL never keep a transaction open across frames.

#### Scenario: A request spans several frames

- **WHEN** a request's message is staged across several frames
- **THEN** the child opens its read transaction only after the commit frame, and closes it before the reply

### Requirement: A child read is pinned and bounded as a Python read

Each child read SHALL be pinned and bounded as the Python read of the same kind is: a snapshot read under `pinned_read` within the request budget, and a Records read under a reader-gate slot within the Records deadline. When the bound runs out, the child SHALL interrupt its read, and the request SHALL report the deadline.

#### Scenario: A checkpoint during a child read

- **WHEN** the store thread bounds the WAL while the child reads a snapshot for a request
- **THEN** the store thread sees the child's read as a pinned read, as it sees a Python snapshot read

#### Scenario: A child Records read meets a closed gate

- **WHEN** the reader gate is closed for a truncating copy and the child must read Records
- **THEN** the request thread waits for a slot as a Python Records read waits, within the Records deadline

### Requirement: The child never writes, and every write still happens once

The child SHALL open no store file for writing. Its reply SHALL carry receipt evidence and write intents as data. Python SHALL perform every write that a Python request makes today, once, with identical content, after the backstop. In `shadow`, Python SHALL apply only its own writes, and SHALL compare the child's intents with them.

#### Scenario: A rust activation that refuses a unit

- **WHEN** a rust activation refuses a unit and delivers a vocabulary-delta block
- **THEN** Python writes the refusal receipt, the boundary receipt and the due-state claim once each, with the content that a Python activation writes

### Requirement: The child lets go of a file before it is replaced

Before a takeover adoption or a sidecar replacement, the serving process SHALL send the child a `release_store` frame for the file. The child SHALL close its connections to the file and acknowledge within the takeover's settle-drain time. Without the acknowledgement, the supervisor SHALL kill the child. The child SHALL reopen a file whose identity has changed.

#### Scenario: Adoption while the child is connected

- **WHEN** a takeover adopts a new canonical store while the child holds connections to the old one
- **THEN** the child closes them and acknowledges, or the supervisor kills it, and no reader holds the old file when the adoption proceeds

### Requirement: The child checks store readiness as Python does

The child SHALL apply the same read readiness checks as Python's store reader: derived rows behind, rows behind and the current parser. It SHALL take the reserved-path rules as data from the serving process.

#### Scenario: A store whose derived rows are behind

- **WHEN** a rust read reaches a store whose derived rows are behind
- **THEN** the child reports the same readiness outcome that the Python path reports for that store

### Requirement: An incompatible child falls back to Python visibly

At start, the child and the serving process SHALL each run a fixed probe text through every FTS5 tokeniser that the store uses and through the query tokeniser, and SHALL compare digests of the tokens. Any mismatch SHALL serve every vault on `python` with the reason `tokenizer_mismatch`. A schema or build mismatch SHALL give the reason `version_mismatch`.

#### Scenario: A child SQLite that tokenises differently

- **WHEN** the child's SQLite returns a different token digest for the probe than the serving process's SQLite
- **THEN** status shows each Rust vault on `python` with the reason `tokenizer_mismatch`

### Requirement: Every fallback names its engine and reason

Every response that Python serves in place of a Rust engine SHALL name the engine and the reason in its diagnostics and in its call-ledger entry.

#### Scenario: A response served on the fallback

- **WHEN** a rust activation falls back to Python for any reason
- **THEN** the response's diagnostics and its call-ledger entry name the engine `python` and the reason

### Requirement: Rust results equal Python's

For the same request at the same snapshot, a rust read SHALL return the same governance outcome, the same released items and the same lexical candidates, scores and order as the Python path. The child's SQLite SHALL build the store's FTS5 tables with the same tokenisers as the serving process's SQLite.

#### Scenario: The same lexical result on both engines

- **WHEN** the same owner activation runs on `python` and on `rust` over one store copy, with tombstones, Records and the caller's purpose present
- **THEN** both return the same lexical candidates, scores, order and released items

### Requirement: The child ports the Records expression functions bit for bit

The child SHALL register bit-exact ports of the Records expression functions `exomem_native_operand_v1` and `exomem_title_fold_v1` under the same names. When the Unicode version that title folding uses differs from the one recorded for the store, the read SHALL fall back to Python with the reason `unicode_version`.

#### Scenario: A Records read on rust

- **WHEN** owner activation reads Records whose query uses an expression index on `exomem_title_fold_v1`
- **THEN** the child uses the index with its own port of the function and returns the same rows as Python

### Requirement: Vector results agree within a stated tolerance

Vector scores on `rust` SHALL agree with Python's within `1e-5` absolute on unit-normalised vectors. Order and threshold cuts SHALL differ only for scores within `1e-5` of each other or of the threshold. A difference within the tolerance that changes which items are released SHALL count as a release diff.

#### Scenario: Vector results within the tolerance

- **WHEN** the same vector lane runs on both engines
- **THEN** the scores agree within `1e-5`, and order or a threshold cut differs only for scores within `1e-5` of each other or of the threshold

### Requirement: One governance kernel decides for both engines

A pure governance kernel with no I/O SHALL compile policies, evaluate membership, decide, compute scope-set levels and narrow by purpose for the child. A kernel call SHALL take every fact it needs as input and SHALL make no lookup during the call. A differential test SHALL require that Python's kernel and the Rust kernel return equal outputs on the same inputs.

#### Scenario: The kernels agree

- **WHEN** the kernel differential test runs its policies, scope sets, audiences and purposes on both kernels
- **THEN** every output is equal, and any difference fails the test

### Requirement: Exactly one kernel decides within a vault

The per-vault setting `governance_kernel` SHALL choose `python`, `shadow` or `rust`. With `rust`, the Rust kernel SHALL decide for the child and for Python's write-side calls, the scope pass included. With `shadow`, Python's kernel SHALL decide, and the Rust kernel's differences SHALL be logged as fingerprints. A `read_engine` of `rust` SHALL be rejected for a vault whose `governance_kernel` is not `rust`. The kernel's identity SHALL be part of the scope-set owner version.

#### Scenario: Switching a vault's kernel

- **WHEN** the owner sets a vault's `governance_kernel` from `python` to `rust`
- **THEN** the vault's scope rows re-derive under the Rust kernel, and reads decide with the same kernel

#### Scenario: A rust read engine on a python kernel

- **WHEN** the config sets a vault's activation engine to `rust` while its `governance_kernel` is `python`
- **THEN** activation reads as `python`, and status names the reason `kernel_not_rust`

### Requirement: Python's release check backstops every Rust-served packet

Until the cut-over for an operation, Python's final release check SHALL run on every packet that the child serves for that operation. The caller SHALL receive what the backstop releases. Every item that the backstop removes SHALL count as a governance diff.

#### Scenario: The backstop removes an item

- **WHEN** the child returns a packet with an item that Python's final release check withholds
- **THEN** the caller does not receive the item, and the item is counted as a governance diff

### Requirement: Parity runs prove that the child served every read

The command-driving tests that can reach the engine SHALL run on `python` and on `rust`. Each rust run SHALL assert, from the client's per-operation counts, that the child served every read. A read that fell back to Python SHALL count as not served. A synthetic turn set SHALL run on both engines over one store copy, and each diff SHALL be kept only as a fingerprint of its stage, its first diverging position and its length delta. The bar SHALL be no governance diff and no release diff.

#### Scenario: A test passes only on the fallback

- **WHEN** a command-driving test passes on `rust` while one of its reads fell back to Python
- **THEN** the rust run fails, because the child did not serve every read

#### Scenario: A diff in the turn set

- **WHEN** a turn's packet differs between the engines
- **THEN** the run records only the diff's stage, first diverging position and length delta, grouped by kind, and keeps neither the turn nor the packet

### Requirement: Parity compares one store revision, or names the skew

The request frame SHALL carry the store revision of Python's snapshot. When the child's transaction reads another revision, Python SHALL refresh its snapshot and send the request once more. A second mismatch SHALL run the request on Python and SHALL count as `revision_skew`, a diff kind of its own that is not a governance diff. The backstop SHALL read at the child's revision.

#### Scenario: The stores differ in revision

- **WHEN** the child's transaction reads a different store revision from the `snapshot_identity` in the request frame, twice
- **THEN** the request runs on Python, and the run counts one `revision_skew` fingerprint, which is not a governance diff

### Requirement: Revision skew is bounded

A parity run, shadow window or gate run SHALL be invalid when `revision_skew` exceeds `read_core.revision_skew_max_share` of its requests, 1% by default.

#### Scenario: A run with too much skew

- **WHEN** 2% of a shadow window's requests end as `revision_skew` under the default cap
- **THEN** the window is reported invalid, and its timings and diff counts do not count toward a release

### Requirement: Parity compares writes as well as packets

The both-engine tests and the turn set SHALL run multi-turn sessions, and SHALL compare the receipt events and due-state claims of each turn, not only its packet. A missing, extra or different write SHALL count as a governance diff.

#### Scenario: A missing due-state claim

- **WHEN** a rust session's second turn delivers no vocabulary-delta claim that the Python session's second turn makes
- **THEN** the run records a governance diff for the write

### Requirement: Shadow runs beside Python and keeps fingerprints only

When an operation's engine is `shadow`, Python SHALL serve the reply and the child SHALL run the same request beside it. The serving process SHALL write each diff's fingerprint and the two timings to a bounded diff log in the state directory. The diff log SHALL hold no turns and no bodies. A reserved-path descriptor SHALL mark the diff log as rebuildable, so that the backup skips it.

#### Scenario: Shadow on a live call

- **WHEN** a caller activates on a vault whose activation engine is `shadow`
- **THEN** the caller receives Python's packet, and the diff log gains at most one fingerprint and two timings for the call

#### Scenario: A backup of the state directory

- **WHEN** the vault backup stages the machine-local state
- **THEN** it skips the diff log

### Requirement: Page term counts are keyed by path and identity

The child SHALL keep page term counts by page path and identity together.

#### Scenario: Two pages share their bytes

- **WHEN** two pages at different paths have the same content hash
- **THEN** the child keeps separate term counts for each path, and each page ranks on its own text

### Requirement: No rust read waits for a load, and an unread index stays visible

A vector or CLIP read on `rust` SHALL be served from the token that the child holds. It SHALL mask lagging paths only within today's catch-up bounds. A unit read SHALL be served only when the child holds the exact read token. Otherwise the lane SHALL report `cold` or `lagging` while the child loads off the request path. A sweep that cannot read SHALL report `not_checked` with a reason, never an empty result.

#### Scenario: A cold CLIP index on rust

- **WHEN** a search runs on `rust` before the child has loaded the vault's CLIP index
- **THEN** the CLIP lane reports itself cold, and the other lanes answer
- **AND** no load runs on the request path

### Requirement: Request reads run ahead of worker reads, and worker reads still progress

The child SHALL run a queued request read before a queued worker read. A worker read that has waited 2 seconds SHALL run at the next free pool thread. The frame-reader thread SHALL run no read.

#### Scenario: A warm-up and a request read at once

- **WHEN** an index warm-up and an activation both wait in the child's queues
- **THEN** the activation's read runs first, and under continuous request load the warm-up starts on the first pool thread that becomes free after it has waited 2 seconds

### Requirement: Child failures degrade visibly

A reply that misses its deadline SHALL degrade its lane as a budget skip does. These SHALL count as faults:
- an exit;
- a protocol error;
- a failed handshake;
- an unanswered ping, which the child answers whatever its load;
- an unacknowledged `release_store`;
- a pool that, by the child's own report in its ping reply, has completed no read for 30 seconds while reads are queued.

A missed deadline SHALL NOT count as a fault.

#### Scenario: A slow reply under load

- **WHEN** a child reply misses its deadline because the serving process is busy
- **THEN** the lane degrades as a budget skip does, and no fault is counted

### Requirement: A faulted child restarts while Python serves

The supervisor SHALL restart the child with capped backoff after a fault. While the child is down, each Rust operation SHALL run on Python with the reason `child_down`.

#### Scenario: The child wedges under load

- **WHEN** the child stops answering pings while requests keep arriving
- **THEN** the supervisor kills and restarts it, and the requests in between run on Python with the reason `child_down`

### Requirement: Repeated faults fall back cold to Python

Three faults within 10 minutes SHALL switch the affected vaults to the Python read path until the setting is written again or the service restarts. On a switch, the child SHALL drop the vault before Python loads its indexes.

#### Scenario: The child crashes repeatedly

- **WHEN** the child exits three times within 10 minutes
- **THEN** status reports the vault on `python` with the reason `faults`, and reads take the Python path

### Requirement: Status names the read engine

Status SHALL show, for each vault and operation, the read-engine setting, the engine in use, any fallback reason, and the served and fallen-back counts. For the child, it SHALL show its faults, restarts and SQLite version. For each index, it SHALL show what the child holds and its lag. A value the service cannot read SHALL show as unknown, never as zero.

#### Scenario: The owner checks status during a fallback

- **WHEN** a vault set to `rust` serves on `python` after repeated faults
- **THEN** `evermatter status` shows the setting `rust`, the engine `python` and the reason

### Requirement: The read engine is a per-vault setting

The machine config SHALL hold the read engine per vault, keyed by the vault's state key, with `python` as the default. An entry SHALL name one engine for the vault or one engine for each operation, from `python`, `shadow`, `rust` and `oracle`. An invalid value SHALL read as `python`, with a reason in status. A change SHALL take effect without a service restart. Switching back to `python` SHALL need no data conversion.

#### Scenario: Switching one operation back

- **WHEN** the owner sets a vault's activation engine from `rust` to `python` and leaves search on `rust`
- **THEN** the next activations take the Python path with today's results, and searches stay on the child

### Requirement: Only the managed service honours a Rust engine

Only the managed serving process SHALL honour a read engine other than `python`. A one-shot command SHALL read through the Python path and SHALL start no child.

#### Scenario: A one-shot command on a rust vault

- **WHEN** the owner runs a one-shot CLI find on a vault set to `rust`
- **THEN** the command reads through the Python path, starts no child, and returns today's result
