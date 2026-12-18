## ADDED Requirements

### Requirement: A supervised Rust child serves owner activation end to end

For owner activation on a vault whose read engine resolves to `rust`, a read child that the managed serving process supervises SHALL serve the request from the turn to the packet. Python SHALL send the turn, the caller's binding and purpose, the encoder's query vectors, the input generations and the state with no store equivalent in the request frame. The child SHALL read every other input from the store. Every other operation and caller SHALL read on Python.

#### Scenario: Owner activation on rust

- **WHEN** the owner calls activation on a vault whose read engine is `rust`
- **THEN** the child assembles the packet from the store, and Python's work on the request is framing, the encoder, the release check, the writes from the child's intents and the MCP surface

#### Scenario: Another caller on a rust vault

- **WHEN** a restricted caller activates, or any caller searches, on a vault whose read engine is `rust`
- **THEN** the request takes today's Python path unchanged

#### Scenario: No rust vault, no child

- **WHEN** every vault on the service resolves to `python`
- **THEN** no read child runs

### Requirement: The child reads the store read-only and never holds a checkpoint open

The child SHALL open each store file with a read-only connection that is also `query_only`. It SHALL read each file in at most one transaction per request, and SHALL never keep a transaction open across requests.

#### Scenario: A request spans several frames

- **WHEN** a request's message is staged across several frames
- **THEN** the child opens its read transactions only after the commit frame, and closes them before the reply

### Requirement: A child read is pinned and bounded as a Python read

Each child request read SHALL be pinned and bounded as the Python read of the same kind is: a snapshot read under `pinned_read` and a Records read under a reader-gate slot, each within the request budget. When the budget runs out, the child SHALL interrupt its read and send its interrupt reply.

#### Scenario: A checkpoint during a child read

- **WHEN** the store thread bounds the WAL while the child reads a snapshot for a request
- **THEN** the store thread sees the child's read as a pinned read, as it sees a Python snapshot read

#### Scenario: A child Records read meets a closed gate

- **WHEN** the reader gate is closed for a truncating copy and the child must read Records
- **THEN** the request thread waits for a slot as a Python Records read waits, within the request budget

### Requirement: The child loads indexes only under a pinned, bounded read and runs no sweep

The child SHALL load an index at start-up and when a sidecar moves beyond the catch-up bounds. It SHALL catch a vector matrix up over the changed paths only, within today's catch-up bounds. A failed or interrupted load SHALL retry with Python's matrix-load backoff, and the lane SHALL report `load_failed` until it succeeds. The child SHALL run no sweep.

#### Scenario: Ingestion during the gate

- **WHEN** an embedded commit changes a few paths while the child holds the vault's matrix
- **THEN** the child catches the matrix up over those paths only, and serves a masked `lagging` view meanwhile

### Requirement: The parent pins and bounds every child load

Before each load or catch-up reads, the child SHALL send `load_begin` and wait for the acknowledgement. The parent SHALL hold `pinned_read` for the file from `load_begin` until `load_end`. The parent SHALL send `load_interrupt` at `read_core.load_budget_seconds`, and SHALL release every load pin it holds when the child faults.

#### Scenario: A load that outlasts its budget

- **WHEN** a vector index load is still reading when the load budget runs out
- **THEN** the parent sends `load_interrupt`, the child stops the read and sends `load_end`, the parent releases the pin, and the lane reports `load_failed` with its next retry time in status

### Requirement: No rust read waits for a load, and vector lanes follow Python's catch-up rule

A vector lane on `rust` SHALL apply Python's rule to the sidecar token that the child reads: exact when the matrix holds it, a masked `lagging` view when the change log names every changed path within the catch-up bounds, and `cold` otherwise. A unit lane SHALL be served only at the exact token. No request SHALL wait for a load. A vector token difference SHALL NOT count as `revision_skew`. A queued request read SHALL run before a queued load.

#### Scenario: A cold vector index on rust

- **WHEN** an activation runs on `rust` before the child has loaded the vault's vector index
- **THEN** the vector lane reports `cold`, the other lanes answer, and no load runs on the request path

### Requirement: The child never writes, and every write still happens once

The child SHALL open no store file for writing. Its reply SHALL carry write intents as data: the disclosure and refusal receipts, due-state claims, the served-context row, the skills invocation pin, heat and session marks, and build requests. Python SHALL apply every write and request-state entry that a Python activation makes today, once, with identical content, on the served, deadline, abstention, fault and late-reply paths.

#### Scenario: A rust activation that refuses a unit

- **WHEN** a rust activation refuses a unit and delivers a vocabulary-delta block
- **THEN** Python writes the refusal receipt, the boundary receipt and the due-state claim once each, with the content that a Python activation writes

### Requirement: A Rust deadline serves the child's partial packet

At its interrupt point, the child SHALL send an interrupt reply with its partial packet and the intents decided so far. When the reply arrives within `read_core.reply_grace_ms`, Python SHALL run the release check and serve it as a budget-limited packet with the degradation `deadline`. The boundary receipt SHALL come from that serving. The request SHALL count as Rust-served and degraded, not as a fallback.

#### Scenario: The budget runs out inside the child

- **WHEN** the request budget runs out while the child assembles a packet, and its interrupt reply arrives within the grace
- **THEN** the caller receives the partial packet that passed the release check, its diagnostics name `deadline`, and the boundary receipt records what it released

### Requirement: The child leaves the final guard its reserve

The frame SHALL carry the inputs of Python's guard reserve, the caller's `full_source_access` bit included. The child SHALL compute the reserve over the items it will serve as Python's stages do. Its interrupt point SHALL be the request budget minus that reserve minus `read_core.reply_grace_ms`. No Rust-path response SHALL outlast the call deadline by more than one stage reserve, the bound that Python's guard keeps today.

#### Scenario: A slow activation near the call deadline

- **WHEN** the child's stages run until its interrupt point
- **THEN** Python's release check runs with at least the reserve that Python's own stages leave it, and the response ends within the call's bound

### Requirement: A plane mismatch at the deadline is skew, not a served packet

When Python's plane recheck fails on an interrupt reply, or no time remains to retry a mismatch, Python SHALL NOT serve the child's packet. It SHALL serve the request on its own path with the reason `revision_skew`.

#### Scenario: A policy change lands during a deadline reply

- **WHEN** the policy fingerprint changes before Python checks an interrupt reply
- **THEN** the caller receives Python's own packet, and the request counts as `revision_skew`

### Requirement: A missing reply falls back and receipts once

When no reply arrives within the grace, or the child faults during a request, Python SHALL serve the request on its own path with the budget that remains, name the fallback reason, and receipt it through the same `finally` block. The request SHALL count as not served. The request's store pin, reader-gate slot, kept `path_outcomes` and released set SHALL stay held until the child's reply arrives or the child exits for any reason, and SHALL be released then.

#### Scenario: The child dies mid-request

- **WHEN** the child exits while it serves an activation
- **THEN** Python serves the activation on its own path with the reason `child_down`, writes its boundary receipt once, and counts the activation as not served

### Requirement: A request with no reply is bounded

When a `no_reply` request has no reply at its request budget plus `read_core.load_budget_seconds`, the supervisor SHALL kill the child, whether or not it answers pings. The reader thread SHALL then release the request's pin and Records slot, and Python SHALL drop the request's kept `path_outcomes` and released set.

#### Scenario: A child that answers pings but never replies

- **WHEN** the child keeps answering pings but sends no reply for a `no_reply` request past the bound
- **THEN** the supervisor kills and restarts the child, and the request's pin, slot and kept outcomes are released

### Requirement: A late reply adds only refusals, after the request ends

Python SHALL apply a reply that arrives after a fallback only after the request's `finally` block has run. It SHALL use only the reply's refusal outcomes. It SHALL drop each refusal whose `(request id, path, outcome)` its own path recorded, and each refusal for a path that its served packet released. A late reply SHALL NOT record a release.

#### Scenario: A late reply for a request that Python served

- **WHEN** the child's reply arrives after Python served the request, released one path and withheld another
- **THEN** Python drops the child's refusals for both paths, writes the child's other refusals once as withheld outcomes, and records no release

### Requirement: Write intents apply after the release check and name no withheld item

Python SHALL install the request state that the release check reads, such as the skills invocation pin, then run the release check, then apply the remaining intents. It SHALL filter the intents by what the release check removed. No release receipt, served-context row, heat mark or session mark SHALL name an item that the release check withheld.

#### Scenario: The release check withholds an item that an intent names

- **WHEN** the child's served-context intent names an item that Python's release check withholds
- **THEN** the served-context row that Python writes omits the item

### Requirement: A census compares every write and request state

A test SHALL record every write and every request-scoped state entry that a later step reads during a Python activation, and SHALL compare them with the child's intents across multi-turn sessions, on the served, deadline, abstention, fault and late-reply paths. A write or state entry with no intent SHALL fail the test.

#### Scenario: A new writer on the activation path

- **WHEN** a change adds a write to the Python activation path and no matching intent
- **THEN** the census test fails and names the write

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

At start, the child and the serving process SHALL each run a probe text that holds every assigned code point of the serving process's Unicode tables through every FTS5 tokeniser that the store uses and through the query tokeniser, and SHALL compare token digests. Any mismatch SHALL serve every vault on `python` with the reason `tokenizer_mismatch`. A schema or build mismatch SHALL give the reason `version_mismatch`.

#### Scenario: A child SQLite that tokenises differently

- **WHEN** the child's SQLite returns a different token digest for the probe than the serving process's SQLite
- **THEN** status shows each Rust vault on `python` with the reason `tokenizer_mismatch`

### Requirement: Every fallback names its engine and reason

Every activation that Python serves in place of `rust` SHALL name the engine and the reason in its diagnostics and in its call-ledger entry.

#### Scenario: A response served on the fallback

- **WHEN** a rust activation falls back to Python for any reason
- **THEN** the response's diagnostics and its call-ledger entry name the engine `python` and the reason

### Requirement: Request state over the frame cap falls back visibly

When the state that a request must send exceeds `read_core.frame_state_max_bytes`, the request SHALL run on Python with the reason `frame_state_over_cap`, and SHALL count as not served.

#### Scenario: A vault with very large plane state

- **WHEN** a vault's governance-plane state exceeds the frame-state cap
- **THEN** its activations run on Python with the reason `frame_state_over_cap`, and the parity and gate runs count them as not served

### Requirement: Rust results equal Python's

For the same request at the same input generations, a rust activation SHALL return the same governance outcome, the same released items and the same lexical candidates, scores and order as the Python path. The child's SQLite SHALL tokenise with the store's FTS5 tokenisers as the serving process's SQLite does.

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

### Requirement: The child reads Python's stored governance and ports its read-side decisions

The child SHALL read the stored scope rows as Python's kernel writes them, and SHALL NOT write or re-derive them. It SHALL port the read-side decisions of owner activation exactly. It SHALL take the governance-plane state that Python sends in the frame, and SHALL make no lookup outside the frame and the store.

#### Scenario: A policy change on a rust vault

- **WHEN** the owner changes a vault's policy and Python's kernel re-derives the scope rows
- **THEN** the child's next activation reads the new rows at the generation that the frame names, and decides as Python decides

### Requirement: Python's release check backstops every Rust-served packet

Python's final release check SHALL run on every packet that the child serves, at the child's input generations. The caller SHALL receive what the release check releases. Every item that the release check removes SHALL count as a governance diff.

#### Scenario: The release check removes an item

- **WHEN** the child returns a packet with an item that Python's final release check withholds
- **THEN** the caller does not receive the item, and the item is counted as a governance diff

### Requirement: Parity runs prove that the child served every activation

The command-driving activation tests that can reach the engine SHALL run on `python` and on `rust`. Each rust run SHALL assert, from the client's counts, that the child served every activation, a `deadline` degradation included. An activation that fell back to Python SHALL count as not served. A synthetic turn set SHALL run on both engines over one store copy, and each diff SHALL be kept only as a fingerprint. The bar SHALL be no governance diff and no release diff.

#### Scenario: A test passes only on the fallback

- **WHEN** a command-driving test passes on `rust` while one of its activations fell back to Python
- **THEN** the rust run fails, because the child did not serve every activation

#### Scenario: A diff in the turn set

- **WHEN** a turn's packet differs between the engines
- **THEN** the run records only the diff's stage, first diverging position and length delta, grouped by kind, and keeps neither the turn nor the packet

### Requirement: The child reads every input at the generation that the frame names

The request frame SHALL name the canonical store revision, the lexical catalogue's generation, the context-catalogue and activation-index generations, the Records store revision and the plane identities. On any mismatch, Python SHALL refresh and send the request once more. A second mismatch SHALL run the request on Python with the reason `revision_skew`, naming the input that differed.

#### Scenario: The canonical store moves between snapshot and read

- **WHEN** the canonical revision that the child reads differs from the frame's `snapshot_identity`, twice
- **THEN** the request runs on Python, and one `revision_skew` fingerprint names the canonical store

### Requirement: The release check reads the plane state that the child read

The plane identities SHALL be the tombstone marker revision, the policy fingerprint, the `_access.yaml` fingerprint and the connector-boundary digest. Python SHALL run the release check inside the tombstone pin, set to the snapshot it sent to the child, and under the policy whose fingerprint the frame names. Before the release check, Python SHALL recheck every plane identity against the vault, and a mismatch SHALL follow the retry and `revision_skew` rule.

#### Scenario: A tombstone lands between the child's read and the release check

- **WHEN** a page is tombstoned after Python sent the frame and before the release check runs
- **THEN** the marker revision differs, and Python sends the request once more rather than checking the child's packet against a different tombstone set

### Requirement: Revision skew is bounded

Every parity run and gate run SHALL report its `revision_skew` rate. A run SHALL be invalid when the rate exceeds `read_core.revision_skew_max_share`, 1% by default. `revision_skew` SHALL be a diff kind of its own and not a governance diff.

#### Scenario: A gate run with too much skew

- **WHEN** 2% of a gate run's requests end as `revision_skew` under the default cap
- **THEN** the gate fails, whatever its CPU and latency figures

### Requirement: Parity compares writes as well as packets

The both-engine tests and the turn set SHALL run multi-turn sessions, and SHALL compare each turn's receipts and due-state claims, not only its packet. A missing, extra or different write SHALL count as a governance diff.

#### Scenario: A missing due-state claim

- **WHEN** a rust session's second turn delivers no vocabulary-delta claim that the Python session's second turn makes
- **THEN** the run records a governance diff for the write

### Requirement: Deadline tests assert the release check, not packet equality

The deadline tests SHALL run on both engines. On `rust`, each SHALL assert the degradation `deadline`, the receipts, and that the served packet is a subset that passed the release check. They SHALL NOT compare whole packets.

#### Scenario: A deadline test on rust

- **WHEN** a deadline test cuts a rust activation at its budget
- **THEN** the test passes when the reason, the receipts and the release check hold, whatever lanes the cut removed

### Requirement: Page term counts are keyed by path and identity

The child SHALL keep page term counts by page path and identity together, in one term store per child under `read_core.term_store_max_bytes`.

#### Scenario: Two pages share their bytes

- **WHEN** two pages at different paths have the same content hash
- **THEN** the child keeps separate term counts for each path, and each page ranks on its own text

### Requirement: Child failures degrade visibly

A lane that misses its lane budget inside the child SHALL degrade as a budget skip does. These SHALL count as faults:
- no reply within the reply grace;
- an exit;
- a protocol error;
- a failed handshake;
- an unanswered ping, which the child answers whatever its load;
- an unacknowledged `release_store`;
- a pool that, by its ping reply, has completed no read for 30 seconds while reads are queued.

An interrupt reply within the grace SHALL NOT count as a fault.

#### Scenario: A slow reply under load

- **WHEN** the child's interrupt reply arrives after the budget but within the grace, because the serving process is busy
- **THEN** Python serves the partial packet with the degradation `deadline`, and no fault is counted

### Requirement: A faulted child restarts while Python serves

The supervisor SHALL restart the child with capped backoff after a fault. While the child is down, each rust activation SHALL run on Python with the reason `child_down`.

#### Scenario: The child wedges under load

- **WHEN** the child stops answering pings while requests keep arriving
- **THEN** the supervisor kills and restarts it, and the activations in between run on Python with the reason `child_down`

### Requirement: Repeated faults fall back cold to Python

Three faults within 10 minutes SHALL switch the affected vaults to the Python read path until the setting is written again or the service restarts. On a switch, the child SHALL drop the vault.

#### Scenario: The child crashes repeatedly

- **WHEN** the child exits three times within 10 minutes
- **THEN** status reports the vault on `python` with the reason `faults`, and activations take the Python path

### Requirement: Status names the read engine

Status SHALL show, for each vault, the read-engine setting, the engine in use, any fallback reason, and the served and fallen-back counts. For the child, it SHALL show its faults, restarts and SQLite version. For each index, it SHALL show the generation that the child holds and its load state. A value the service cannot read SHALL show as unknown, never as zero.

#### Scenario: The owner checks status during a fallback

- **WHEN** a vault set to `rust` serves on `python` after repeated faults
- **THEN** `evermatter status` shows the setting `rust`, the engine `python` and the reason

### Requirement: The read engine is a per-vault setting

The machine config SHALL hold the read engine per vault, keyed by the vault's state key, from `python`, `rust` and `oracle`, with `python` as the default. An invalid value SHALL read as `python`, with a reason in status. A change SHALL take effect without a service restart. Switching back to `python` SHALL need no data conversion.

#### Scenario: Switching a vault back

- **WHEN** the owner sets a vault's read engine from `rust` to `python`
- **THEN** the next activations take the Python path with today's results, and the child drops the vault

### Requirement: Only the managed service honours a Rust engine

Only the managed serving process SHALL honour `rust`, and in this change only under the `EVERMATTER_READ_ENGINE` override. A one-shot command SHALL read through the Python path and SHALL start no child. Without the override or a binary at `read_core.child_path`, a rust vault SHALL read on Python with the reason `not_installed`. A binary whose sha256 differs from `read_core.child_sha256` SHALL NOT launch, and every vault SHALL read on Python with the reason `child_unverified`.

#### Scenario: An unverified child binary

- **WHEN** the binary at `read_core.child_path` has a sha256 other than `read_core.child_sha256`
- **THEN** the supervisor launches nothing, and status shows each Rust vault on `python` with the reason `child_unverified`

#### Scenario: A one-shot command on a rust vault

- **WHEN** the owner runs a one-shot CLI command on a vault set to `rust`
- **THEN** the command reads through the Python path, starts no child, and returns today's result
