## ADDED Requirements

### Requirement: A Rust read binary serves owner activation only inside the gate harness

Under the test override `EVERMATTER_READ_ENGINE` and a harness variable that names the child's command, owner activation SHALL send its request to a child. Python SHALL serve the reply through its release check and intent applier. Python SHALL send the turn, the caller's binding and purpose, the encoder's query vectors, the input generations and the digests of the state with no store equivalent. Without both variables, no child SHALL start. Every other operation and caller SHALL read on Python.

#### Scenario: Owner activation under the harness

- **WHEN** the harness runs owner activation with the override set to `rust`
- **THEN** the read binary assembles the packet from the store copy, and Python's work is framing, the encoder, the release check, the writes from the binary's intents and the MCP surface

#### Scenario: Another caller under the harness

- **WHEN** a restricted caller activates, or any caller searches, under the harness override
- **THEN** the request takes today's Python path unchanged

#### Scenario: No harness, no child

- **WHEN** the serving process runs without the harness variables
- **THEN** no child starts, and the per-vault read-engine setting does not accept `rust`

### Requirement: A replay child measures Python's remainder before the port

A replay child SHALL speak the read binary's protocol and return recorded packets and intents from a Python run of the same turns. The harness SHALL measure Python's remainder per activation against it, quiet and at the live write rate, as p50 and p95. With a pre-registered maximum speed-up of 4, the programme SHALL stop before the port when (Python's quiet wall p50 − the remainder's quiet p50) ÷ (the scaled budget − the remainder's quiet p50) exceeds 4.

#### Scenario: The Python half leaves no room

- **WHEN** the remainder's quiet p50 leaves so little of the scaled budget that the port would need more than a fourfold speed-up
- **THEN** the harness reports the stop, and no port work starts until the owner decides

### Requirement: The binary reads the store read-only and never holds a checkpoint open

The binary SHALL open each store file with a read-only connection that is also `query_only`. It SHALL read each file in at most one transaction per request, and SHALL never keep a transaction open across requests.

#### Scenario: A request spans several frames

- **WHEN** a request's message is staged across several frames
- **THEN** the binary opens its read transactions only after the commit frame, and closes them before the reply

### Requirement: The waiting Python thread pins every binary read

The Python thread that waits for a binary read SHALL hold the pin that a Python read of the same kind takes: `pinned_read` for a snapshot read or a load, and a reader-gate slot for a Records read. It SHALL release the pin only after the reply arrives or the binary has exited. A request read SHALL end at its interrupt point, and a load at the load budget.

#### Scenario: A checkpoint during a binary read

- **WHEN** the store thread bounds the WAL while the binary reads a snapshot for a request
- **THEN** the store thread sees the binary's read as a pinned read, as it sees a Python snapshot read

#### Scenario: A binary Records read meets a closed gate

- **WHEN** the reader gate is closed for a truncating copy and the binary must read Records
- **THEN** the request thread waits for a slot as a Python Records read waits, within the request budget

### Requirement: A missing reply ends with the binary's exit

When no reply arrives within `read_core.reply_grace_ms` after the interrupt point or an `interrupt` frame, the waiting thread SHALL kill the binary and wait for its exit before it releases its pin and slot. The Python half SHALL start a new binary at the next request.

#### Scenario: A binary that never replies

- **WHEN** the binary sends no reply for a request past the grace
- **THEN** Python kills it, releases the request's pin only after the exit, and serves the request on its own path with the reason `no_reply`

### Requirement: Python asks for every load and the binary runs no sweep

Python's loader thread SHALL ask for each full load and each catch-up, at start-up and when a reply reports a lane behind. The binary SHALL catch a vector matrix up over the changed paths only, within today's catch-up bounds. A failed or interrupted load SHALL retry with Python's matrix-load backoff, and the lane SHALL report `load_failed` until it succeeds. The binary SHALL run no sweep.

#### Scenario: Ingestion during the gate

- **WHEN** an embedded commit changes a few paths while the binary holds the vault's matrix
- **THEN** the binary serves a masked `lagging` view, and Python's loader thread asks for a catch-up over those paths only

### Requirement: No binary read waits for a load, and vector lanes follow Python's catch-up rule

A vector lane SHALL apply Python's rule to the sidecar token that the binary reads: exact when the matrix holds it, a masked `lagging` view when the change log names every changed path within the catch-up bounds, and `cold` otherwise. A unit lane SHALL be served only at the exact token. No request SHALL wait for a load. A vector token difference SHALL NOT count as `revision_skew`.

#### Scenario: A cold vector index

- **WHEN** an activation reaches the binary before it has loaded the vault's vector index
- **THEN** the vector lane reports `cold`, the other lanes answer, and no load runs on the request path

### Requirement: The binary never writes, and every write still happens once

The binary SHALL open no store file for writing. Its reply SHALL carry write intents as data: the disclosure and refusal receipts, due-state claims, the served-context row, the selected units of the held blocks, heat and session marks, and build requests. Python SHALL apply every write and request-state entry that a Python activation makes today, once, with identical content, on the served and abstention paths.

#### Scenario: A rust activation that refuses a unit

- **WHEN** a rust activation refuses a unit and delivers a vocabulary-delta block
- **THEN** Python writes the refusal receipt, the boundary receipt and the due-state claim once each, with the content that a Python activation writes

### Requirement: A request the binary does not serve is Python's alone

On `deadline`, `no_reply`, `revision_skew`, a second `state_missing` or an exit, Python SHALL serve the request on its own path, and that path SHALL make every write. Python SHALL discard every reply for the request, whenever it arrives, and SHALL keep no outcome for it. The request SHALL count as not served.

#### Scenario: A reply that arrives after the fallback

- **WHEN** the binary's reply arrives after Python has taken the request onto its own path
- **THEN** Python discards the reply, and the request's writes and receipts are exactly those of Python's path

### Requirement: The binary stops at its interrupt point

The interrupt point SHALL be the call's request budget minus `ACTIVATION_STAGE_RESERVE_SECONDS` minus `read_core.reply_grace_ms`. At that point the binary SHALL stop its reads and send an interrupt reply with no packet and no intents. Python SHALL then serve the request on its own path under today's call-deadline bound, with the reason `deadline`.

#### Scenario: The budget runs out inside the binary

- **WHEN** the request budget runs out while the binary assembles a packet
- **THEN** the binary sends its interrupt reply, Python serves its own packet within the call's bound, and the request counts as not served

### Requirement: Write intents apply after the release check and name no withheld item

Python SHALL install the request state that the release check reads, such as the pins of the held blocks that Python rendered, then run the release check, then apply the remaining intents. It SHALL filter the intents by what the release check removed. No release receipt, served-context row, heat mark or session mark SHALL name an item that the release check withheld.

#### Scenario: The release check withholds an item that an intent names

- **WHEN** the binary's served-context intent names an item that Python's release check withholds
- **THEN** the served-context row that Python writes omits the item

### Requirement: A census compares every write and request state

A test SHALL record every write and every request-scoped state entry that a later step reads during a Python activation, and SHALL compare them with the binary's intents across multi-turn sessions, on the served, abstention and not-served paths. A write or state entry with no intent SHALL fail the test.

#### Scenario: A new writer on the activation path

- **WHEN** a change adds a write to the Python activation path and no matching intent
- **THEN** the census test fails and names the write

### Requirement: State with no store equivalent crosses by digest

Python SHALL compute each state item's sha256 once per identity that it already holds, and SHALL send only the digests in the request frame. The binary SHALL keep item bytes in a cache keyed by digest, up to `read_core.state_cache_max_bytes`. On a missing digest, the binary SHALL reply `state_missing`, and Python SHALL send the item once and resend the request once.

#### Scenario: A due-state projection the binary has not seen

- **WHEN** a request names a due-state digest that the binary's cache lacks
- **THEN** the binary replies `state_missing`, Python sends the projection once, and the resent request is served from the cache

### Requirement: The binary checks store readiness as Python does

The binary SHALL apply the same read readiness checks as Python's store reader: derived rows behind, rows behind and the current parser. It SHALL take the reserved-path rules as data from the serving process.

#### Scenario: A store whose derived rows are behind

- **WHEN** a binary read reaches a store whose derived rows are behind
- **THEN** the binary reports the same readiness outcome that the Python path reports for that store

### Requirement: An incompatible binary invalidates the harness run

At start, the binary and the serving process SHALL each run a probe text that holds every assigned code point of the serving process's Unicode tables through every FTS5 tokeniser that the store uses and through the query tokeniser, and SHALL compare token digests. Any mismatch SHALL make the harness run invalid with the reason `tokenizer_mismatch`. A schema or build mismatch SHALL give `version_mismatch`.

#### Scenario: A binary SQLite that tokenises differently

- **WHEN** the binary's SQLite returns a different token digest for the probe than the serving process's SQLite
- **THEN** the harness run stops as invalid and names `tokenizer_mismatch`

### Requirement: Rust results equal Python's

For the same request at the same input generations, a rust activation SHALL return the same governance outcome, the same released items and the same lexical candidates, scores and order as the Python path. The binary's SQLite SHALL tokenise with the store's FTS5 tokenisers as the serving process's SQLite does.

#### Scenario: The same lexical result on both engines

- **WHEN** the same owner activation runs on `python` and on `rust` over identical store copies, with tombstones, Records and the caller's purpose present
- **THEN** both return the same lexical candidates, scores, order and released items

### Requirement: The binary ports the Records expression functions bit for bit

The binary SHALL register bit-exact ports of the Records expression functions `exomem_native_operand_v1` and `exomem_title_fold_v1` under the same names. When the Unicode version that title folding uses differs from the one recorded for the store, the harness run SHALL be invalid with the reason `unicode_version`.

#### Scenario: A Records read on rust

- **WHEN** owner activation reads Records whose query uses an expression index on `exomem_title_fold_v1`
- **THEN** the binary uses the index with its own port of the function and returns the same rows as Python

### Requirement: Vector results agree within a stated tolerance

Vector scores on `rust` SHALL agree with Python's within `1e-5` absolute on unit-normalised vectors. Order and threshold cuts SHALL differ only for scores within `1e-5` of each other or of the threshold. A difference within the tolerance that changes which items are released SHALL count as a release diff.

#### Scenario: Vector results within the tolerance

- **WHEN** the same vector lane runs on both engines
- **THEN** the scores agree within `1e-5`, and order or a threshold cut differs only for scores within `1e-5` of each other or of the threshold

### Requirement: The binary reads Python's stored governance and ports its read-side decisions

The binary SHALL read the stored scope rows as Python's kernel writes them, and SHALL NOT write or re-derive them. It SHALL port the read-side decisions of owner activation exactly. It SHALL take the governance-plane state that Python names by digest, and SHALL make no lookup outside its state cache and the store.

#### Scenario: A policy change under the harness

- **WHEN** the owner changes a vault's policy and Python's kernel re-derives the scope rows
- **THEN** the binary's next activation reads the new rows and the new policy digest, and decides as Python decides

### Requirement: Python's release check backstops every Rust-served packet

Python's final release check SHALL run on every packet that the binary serves, at the binary's input generations. The caller SHALL receive what the release check releases. Every item that the release check removes SHALL count as a governance diff.

#### Scenario: The release check removes an item

- **WHEN** the binary returns a packet with an item that Python's final release check withholds
- **THEN** the caller does not receive the item, and the item is counted as a governance diff

### Requirement: Python renders and guards every held block

For each block that terminal egress restores from the invocation's pins (the map, the turn slice, task context, skills, stance, domain profiles and positions), Python SHALL render the block from the units that the binary selected. The release check SHALL then guard it by today's rule for that block. Nothing that the binary rendered SHALL reach the caller. A difference between the two renderings SHALL count as a release diff.

#### Scenario: A stance unit that the release check withholds

- **WHEN** the binary selects a stance unit that Python's release check withholds
- **THEN** the caller receives an empty stance block with the state `unavailable`, as today

#### Scenario: Task context whose source changed

- **WHEN** a source that the binary selected for task context changes version before the release check
- **THEN** Python's own rendering fails its source recheck, and the caller receives task context as `unavailable`

#### Scenario: A map item that the release check withholds

- **WHEN** the binary selects a map item that Python's release check withholds
- **THEN** Python's rendered map omits the item, as today, and no map text from the binary reaches the caller

### Requirement: Parity runs prove that the binary served every activation

The command-driving activation tests that can reach the engine SHALL run on `python` and, under the harness override, on `rust`. Each rust run SHALL assert, from the client's counts, that the binary served every activation. A request that ended as `deadline`, `no_reply` or `revision_skew` SHALL count as not served. A synthetic turn set SHALL run on both engines over identical store copies, and each diff SHALL be kept only as a fingerprint. The bar SHALL be no governance diff and no release diff.

#### Scenario: A test passes only on the fallback

- **WHEN** a command-driving test passes on `rust` while one of its activations was served by Python's own path
- **THEN** the rust run fails, because the binary did not serve every activation

#### Scenario: A diff in the turn set

- **WHEN** a turn's packet differs between the engines
- **THEN** the run records only the diff's stage, first diverging position and length delta, grouped by kind, and keeps neither the turn nor the packet

### Requirement: The binary reads every input at the generation that the frame names

The request frame SHALL name the canonical store revision, the lexical catalogue's generation, the context-catalogue and activation-index generations, the Records store revision and the plane identities. On any mismatch, Python SHALL refresh and send the request once more. A second mismatch, or no time to retry, SHALL run the request on Python's own path with the reason `revision_skew`, naming the input that differed.

#### Scenario: The canonical store moves between snapshot and read

- **WHEN** the canonical revision that the binary reads differs from the frame's `snapshot_identity`, twice
- **THEN** the request runs on Python's own path, and one `revision_skew` fingerprint names the canonical store

### Requirement: The release check reads the plane state that the binary read

The plane identities SHALL be the tombstone marker revision and fingerprint, the policy fingerprint, the `_access.yaml` fingerprint and the connector-boundary digest. Python SHALL run the release check inside the tombstone pin, set to the snapshot it sent, and under the policy whose fingerprint the frame names. Before the release check, Python SHALL recheck every plane identity, and a mismatch SHALL follow the retry and `revision_skew` rule.

#### Scenario: A tombstone lands between the binary's read and the release check

- **WHEN** a page is tombstoned after Python sent the frame and before the release check runs
- **THEN** the marker revision differs, and Python sends the request once more rather than checking the binary's packet against a different tombstone set

### Requirement: Revision skew is bounded

Every parity run and gate run SHALL report its `revision_skew` rate. A run SHALL be invalid when the rate exceeds `read_core.revision_skew_max_share`, 1% by default. `revision_skew` SHALL be a diff kind of its own and not a governance diff.

#### Scenario: A gate run with too much skew

- **WHEN** 2% of a gate run's requests end as `revision_skew` under the default cap
- **THEN** the gate fails, whatever its latency and CPU figures

### Requirement: Parity compares writes as well as packets

The both-engine tests and the turn set SHALL run multi-turn sessions, and SHALL compare each turn's receipts and due-state claims, not only its packet. A missing, extra or different write SHALL count as a governance diff.

#### Scenario: A missing due-state claim

- **WHEN** a rust session's second turn delivers no vocabulary-delta claim that the Python session's second turn makes
- **THEN** the run records a governance diff for the write

### Requirement: Page term counts are keyed by path and identity

The binary SHALL keep page term counts by page path and identity together, in one term store per binary under `read_core.term_store_max_bytes`.

#### Scenario: Two pages share their bytes

- **WHEN** two pages at different paths have the same content hash
- **THEN** the binary keeps separate term counts for each path, and each page ranks on its own text

### Requirement: The quiet gate uses a scaled budget

The scaled budget SHALL be 1 s × the smaller of `c` and 1, where `c` is the copy's quiet request-thread CPU per activation ÷ the live median for quiet calls, recomputed on each run. The quiet arm SHALL pass only when the Rust path's activation wall p50 is at most the scaled budget, and SHALL report intrinsic `k` without gating on it.

#### Scenario: A copy that runs heavier than live

- **WHEN** a run's `c` is above 1
- **THEN** the scaled budget stays at 1 s, and calibration does not loosen the bar

#### Scenario: A quiet arm over budget

- **WHEN** the Rust path's quiet wall p50 exceeds the scaled budget
- **THEN** the gate fails, whatever `k` reports

### Requirement: A loaded arm compares only against decontended Python

At each loaded level, Python SHALL count as decontended when its median request-thread CPU per call ÷ its quiet median, divided by the encoder's CPU inflation at that level, is at most 1.25. A judged loaded arm SHALL pass only when Rust's p95 is at most 0.7 times decontended Python's and its process CPU per activation is no higher. A loaded arm with no decontended Python SHALL be "not judged".

#### Scenario: A loaded arm before decontention ships

- **WHEN** Python's normalised request CPU at a loaded level exceeds 1.25 times its quiet value
- **THEN** the harness reports the arm as not judged, and the quiet arm answers the gate alone when no loaded arm is judged
