## Context

This design moves the read path of Evermatter from Python to a supervised Rust child. The child serves activation first, then search and the other read tools, governance included. Python keeps the models and the encoder, ingestion and writes, and the MCP and HTTP surface.

**What the request costs today.** On real clients, the activation request thread spends most of its time on its own Python CPU. That CPU is spread over many stages: task context, lexical ranking, projection, the vocabulary delta, skills and carry. Inside those stages it goes to governance, SQLite reads, page parsing and registry loading. Stage CPU does not grow with the turn's length, so much of the work is the same for every turn.

**What a partial port gives.** This branch added the engine seam (`read_engine.py`) and an `oracle` engine that answers every index stage at no cost in the serving process. The contention drill ran `python` against `oracle`, and activation did not get faster. A Rust index core alone therefore cannot reach the bar. Only the whole path can.

**What the request path reads from the filesystem.** A static trace of the owner's `activate_context` path in store mode found:

| Read | Where | Store equivalent |
|---|---|---|
| Page bodies, registries, the find corpus, freshness, the vocabulary warm path | `vault.read_bounded_guarded_bytes`, `registry.load`, `find.FreshnessSnapshot` | Yes, already store-backed |
| Tombstones and policy in `_Governance` | `lifecycle.tombstone_snapshot`, `policy.load` | No. Stat and glob on every call |
| `_access.yaml` | `access.py`, `working_set.py` | No |
| The connector-boundary requirement file | `connector_boundary.py`, `vocabulary/instances.py` | No |
| Path resolution of each source reference | `context_task`, `vault_store/read.py` `_key_below` | Replaceable by lexical confinement over `owned_page` |
| State-directory files outside `vault_store` | the context catalogue and activation index sidecars, the Records collection store, `.governance.sqlite`, the due-state JSON, the time-zone file, the store mode manifest, the collection `ReadScope` proof | SQLite files can be opened by the child. The others have no store equivalent |

The trace did not cover `sensed_model`, upkeep, working-set heat, `bootstrap.added_entries`, capture method, the turn-slice lanes, the raw-protection scan, `freshness.recall_is_live` or the background fold.

**Earlier decisions that this design revises.**
- This change's earlier D2 kept the core away from every database file. D2 below replaces it.
- This change's earlier D5 and the `move-store-hot-paths-to-rust` proposal kept governance in Python. D5 below reverses that.
- `move-store-hot-paths-to-rust` D1 requires a native call to release the GIL for its whole length. D5 below amends it for bounded pure calls.

## Goals / Non-Goals

**Goals**
- A Rust child serves each Rust operation from turn in to packet out, reading the store read-only.
- One governance kernel decides for both engines.
- Exact parity with Python on governance and release, proven on both engines and on a synthetic turn set.
- A measured gate after Phase 1 decides whether the full port continues.
- Rollout one operation at a time: shadow, then serving, with an instant switch back.

**Scope by phase**
- **Phase 0.** The filesystem trace (done), a live-shaped instrument and a Python baseline.
- **Phase 1.** Owner activation end to end: admission and release, the catalogue, task context, projection, skills, the vocabulary delta, lexical and carry, fusion and packet assembly. The owner caller's governance inputs are in scope: tombstones, the Records that owner activation reads (`activation.subject_records_reserve`) and the caller's purpose.
- **Phase 2.** Search (`ask_memory`), the remaining read tools, the restricted callers and authorisation sessions, shadow and rollout.

**Non-Goals**
- **Writes.** Ingestion and every write stay in Python. A later change moves writes to Rust on the same store layer, once read parity holds.
- **Models.** The encoder, reranking, OCR, ASR and media stay in Python.
- **The governance plane in the store.** Moving `_Governance`, `_access.yaml` and the connector-boundary requirement into store rows is its own change (D16).
- **Caching in Python.** The parallel caching change owns it.
- **One-shot commands** (D10) and **Cloud cells**.

## Invariants

Each decision below serves one or more of these invariants. Each invariant applies on every path that it covers, not only on the path where it was found.

- **I1. The child never writes.** Every write that a Python request makes today still happens, once, with identical content, and Python makes it (D17).
- **I2. One kernel per vault.** Within one vault, the scope rows that the scope pass writes and the decisions that reads make come from the same kernel (D5, D10).
- **I3. Same pin, same bound.** A child read is pinned and bounded exactly as the Python read of the same kind is (D2).
- **I4. One revision, or a named skew.** Parity compares the engines at one store revision, or it names the skew as its own kind (D13).
- **I5. The gate measures the same work.** The gate compares Rust and Python doing the same work, under the same conditions, with the same lanes served (D14).
- **I6. One tokeniser behaviour.** Query tokens come from the same tokeniser behaviour that built the index (D2, D4).
- **I7. A bounded GIL hold.** A kernel call that holds the GIL stays under a stated bound (D5).
- **I8. A release difference is a release diff.** Any difference, inside a stated tolerance or not, that changes which items are released counts as a release diff (D4, D13).

## Decisions

### D1. One supervised child, framed messages over inherited pipes

The managed serving process starts one read child, lazily, when the first vault resolves to a Rust engine (D10). The child serves every such vault. It runs at normal priority, because it serves the request path. It starts with an allowlisted environment, as `sensor_worker` does, and takes its CPU thread count from `runtime_resources.resolve_policy()`.

**Transport.** Messages travel over the child's inherited standard input and output, on every platform. Each frame is:
- a big-endian `u32` header length;
- a JSON header `{id, op, vault, class, …, blocks[]}` of at most 64 KiB;
- the binary blocks that the header lists.

A block is one of these kinds:
- `u32`, `f32` or `f64` little-endian arrays;
- `bytes`, an opaque byte string;
- `strs`, a list of byte strings with `u32` lengths.

Paths, turns and texts cross only in byte blocks, never in the header. Paths are encoded as UTF-8 with `surrogatepass`. The child treats them as opaque bytes. Byte order equals code point order, which is today's tie-break order.

**Frame size and staging.** A frame stays at or under 4 MiB. A larger message is staged: `begin`, any number of `part` frames, then one `commit`. Each `begin` carries a stage id that Python allocates, so stages from different request threads interleave safely on one pipe. The child discards an uncommitted stage 60 seconds after its last frame. It replies `stage_unknown` to a `part` or `commit` that names no open stage, which is an ordinary reply, not a fault.

Only the parent holds the pipes, so they need no name and no ACL. End of file tells the child that its parent has gone.

**Schema.** One schema file, `native/read-core/protocol.json`, defines every operation, header field and block. The Rust and Python bindings each load or generate from it, and a test fails when either binding drifts.

**Python side.** One writer lock serialises frames, so a request waits behind at most one frame. One blocking reader thread matches replies to futures by `id`, because Windows cannot select on anonymous pipes. Each future waits at most until its operation's deadline.

**What crosses per request.** The request frame carries the turn, the caller's binding and purpose, and the encoder's query vectors, which Python computes. It also carries the state that has no store equivalent yet (D16), up to the cap `read_core.frame_state_max_bytes` (default 16 MiB, staged across frames). The reply carries the packet, the write intents of D17 and the child's per-stage spans. Everything else the child reads from the store (D2).

Alternatives considered:
- **A Unix socket or a Windows named pipe.** Rejected: a rendezvous name needs an ACL and cleanup, and the parent already holds the child's pipes.
- **gRPC or Cap'n Proto.** Rejected: a code generator and a second runtime for one local client.
- **The read path as a PyO3 module.** Rejected: it would load a second SQLite library into the serving process (`move-store-hot-paths-to-rust` D1). The governance kernel opens no SQLite, so it may load as a module (D5).

### D2. The child reads the store directly, read-only

The child opens the store and every SQLite sidecar that its operations read: the lexical sidecar, the vector sidecars and the context catalogue sidecar. It never writes (I1, D17).

**Why not stream rows from Python.** A cold activation reads catalogue rows, resolver entries, lexical candidates and page bodies. CPython's `sqlite3` releases and takes back the GIL on every step, and builds a Python object for every row (`runtime_resources.py`). Streaming would keep exactly the per-row cost that this change removes. Keeping the rows in the child incrementally would build a second database.

**How the child opens a file.**
- `mode=ro` and `PRAGMA query_only`, from a small pool of connections per file.
- One short read transaction per request, opened when the request frame arrives and closed before the reply. A transaction never spans frames.

**Pins and bounds (I3).** Each child read is pinned and bounded as the Python read of the same kind is.
- **Snapshot reads of the store.** A Python snapshot read takes `connection.pinned_read` (`vault_store/read.py`, `snapshot`), not a reader-gate slot. The store thread's WAL bound names the oldest pin. So the waiting Python request thread holds `pinned_read` for the child's read, under a fixed holder label. The request budget bounds it.
- **Records reads.** A Python Records read takes a reader-gate slot (`take_store_read`, or `take_reserve` for a short internal reader), bounded by the Records deadline (`reader_gate.default_lifetime`). So the request thread takes the same slot for the child's Records read, with the same bound.
- **The interrupt.** When the bound runs out, the child calls `sqlite3_interrupt` on its connection, and the request reports the deadline.

**The earlier D2's four reasons, answered.**
1. **Checkpoints.** An open reader blocks the `TRUNCATE` checkpoint under `busy_timeout=0` (`collection_store/connection.py`). The pin makes the child's read visible to the store thread's WAL bound, as a Python snapshot read is. The reader gate closes to new Records slots while the truncating copy runs, and a child Records read waits for it as a Python one does.
2. **Replaced files.** A writer takeover's settlement installs the replica over the store file under `closed_for_copy`, which requires that no reader holds it open (`collection_store/admission.py`). The lexical sidecar detects replacement by `(st_dev, st_ino)` and publishes under a cross-process lock (`lexstore.py`).
   - The child reopens a file whose identity has changed.
   - Before an adoption or a replacement, Python sends a `release_store` frame. The child closes its connections to the file and acknowledges within `takeover.SETTLE_DRAIN_SECONDS`. Without the acknowledgement, the supervisor kills the child (D8).
   - On Windows, `os.replace` fails while any process holds a handle to the target. A pooled child handle can therefore make a sidecar publish fail. `release_store` covers every publisher in the serving process; the drill of D13 tests a publisher in another process.
   - The child opens a vector sidecar for each load or catch-up and closes it after.
3. **Guards.** `store_guard.py` is not a security boundary. Leases, claims and mutation locks are write authority, so a reader needs none of them. The child ports the read readiness checks: `derived_behind`, `rows_behind` and `require_current_parser` (`vault_store/read.py`). It takes `reserved_paths` as data, never as a second copy in Rust.
4. **SQLite parity.** Two processes on one WAL is normal SQLite use. The hazard that `move-store-hot-paths-to-rust` D1 names is two SQLite libraries in one process. D4 states what the child's SQLite must match.

**Version handshake.** Within 5 seconds of start, the child reports its schema hash, its build, `sqlite_version()` and its compile options.
- A schema or build mismatch serves every vault on `python` with the reason `version_mismatch`.
- **The tokeniser probe (I6).** The handshake runs a fixed probe text through each FTS5 tokeniser that the store uses (`unicode61`, `trigram`, `ascii`), on the child's SQLite and on the serving process's SQLite. It also runs the probe through `bm25.tokenize` and through the child's port. Each side reports a digest of the tokens. Any mismatch serves every vault on `python` with the reason `tokenizer_mismatch`. A missing feature fails the probe the same way. The SQLite version alone decides nothing.

**What this removes.** The earlier vector feed goes: the 512-row batches, the staged loads and patches, the refusing `stale_base` reply and the lexical `need_rows` and `need_texts` exchange.

Alternatives considered:
- **Python streams the rows.** Rejected above.
- **A long-lived read transaction.** Rejected: it would hold the WAL open across checkpoints.
- **A reader-gate slot for every child read.** Rejected: canonical snapshot reads take no slot in Python, and the slots are sized for Records reads.

Risks that would change this decision:
- Child reads that make the WAL grow under ingestion.
- Adoption on Windows that stays unreliable even with the acknowledgement and the kill.

The drills in D13 test both.

### D3. Lexical statistics are content-addressed inside the child

The child moves today's admitted-statistics algorithm into Rust and reads its inputs itself, within the request's one transaction. So every read of one request sees one snapshot.

**The child keeps three structures for each vault:**
- **The term store.** For each `(path, identity)` pair, the page's token count and its term counts. The identity alone is not enough: the stemmed text also reads the page path, so two pages with the same bytes, or a renamed page, have different texts under one identity. Today's code reuses term counts only for the same path and identity, and the child does the same. It splits the stemmed text exactly as Python's `str.split()` does.
- **Statistics entries.** Each holds an admitted corpus: its pages with their identities and row attributes, the postings, the page lengths and the Okapi figures. An entry is keyed by today's fingerprint over the admitted rows' path-and-identity frames, and by a digest of the row attributes that the identity does not cover (`rowid`, `in_kb`, `in_vault`, `carried`, the navigation flag and the status label).
- **Bounds.** At most 4 statistics entries per vault, as `_ADMITTED_STATISTICS_MAX`. The term store keeps the identities that a held entry references, plus the most recently used others, up to the cap `read_core.term_store_max_bytes` (default 256 MiB). Status shows the cap and the bytes in use.

The `(path, identity)` pair changes with the text, and the keys cover every other input. So a cached entry can only serve the snapshot that it matches, and a cold child costs what today's first build costs.

### D4. Exact read parity

The child ports exactly what Python does. Where a Python result depends on a library, the child reproduces that library's result.

- **The tokeniser (I6).** The child ports `bm25.tokenize`, including its Snowball stemmers, bit for bit. The handshake probe of D2 compares the port with Python's at every start. The parity runs of D13 include unspaced-script and mixed-script turns.
- **Okapi.** The scorer reproduces `rank_bm25` 0.2.2 in `f64` with the same order of operations. The idf floor averages over the admitted vocabulary in first-seen order. The token list keeps its order and its duplicates.
- **FTS5.** The child's SQLite must build the store's FTS5 tables with the same tokenisers: `unicode61 remove_diacritics 0` with the categories `L* N* Co M*` (`lexstore._FTS_TOKENIZE`), `trigram` with `case_sensitive 1`, and `ascii` with `detail=none`. It also needs `bm25()` and `json_each`. The handshake probe of D2 checks the tokenisers at every start, and a test runs the tokeniser checks against the child's own SQLite.
- **Records expression functions.** The Records store has expression indexes on two Python functions: `exomem_native_operand_v1` (`collection_store/native_operands.py`) and `exomem_title_fold_v1` (`collection_store/title_fold.py`). The child registers bit-exact Rust ports under the same names. Title folding depends on the Unicode version of `unicodedata`. The child checks the Unicode version recorded for the store and falls back to Python with a reason when it differs.
- **Vectors.** numpy's BLAS and Rust sum products in different orders, so vector scores can differ in their last bits.
  - Scores agree within `1e-5` absolute on unit-normalised vectors.
  - Order agrees except among results whose scores lie within `1e-5` of each other.
  - A threshold cut can flip only for a score within `1e-5` of the threshold.

  Lexical, governance and release results stay exact. A vector difference inside the tolerance that changes which items are released counts as a release diff (I8).
- **Registries as data.** Registry behaviours, roles and learned cues come from the store's registry rows, never from constants in Rust.

### D5. One governance kernel, and Python's release check as a backstop

**The decision.** One pure Rust crate holds the governance kernel. It has no I/O, no SQLite and no calls back into Python. It covers:
- compiling a policy from its bytes;
- evaluating membership over facts (`membership.evaluate_path_selectors`, `membership.evaluate_subject`, `connector_boundary._membership_sets`);
- the decision (`governance/decisions.py` `decide`);
- the scope-set level (`egress.scope_set_level`);
- purpose narrowing (`egress._declared_purpose`).

The child links the crate. Python calls it through a thin PyO3 module, and Python's governance functions become wrappers over it.

**One kernel per vault (I2).** The PyO3 module ships in the companion wheel with the child binary (D12). The per-vault setting `governance_kernel` (D10) chooses the kernel:
- `python`: Python's kernel decides for everything. The vault runs today's code unchanged.
- `shadow`: Python's kernel decides. The Rust kernel also runs on the vault's real facts, and the differences go to the diff log of D15 as fingerprints.
- `rust`: the Rust kernel decides for the child and for Python's write-side calls alike, the scope pass included.

`read_engine` `rust` requires `governance_kernel` `rust`, and validation rejects any other pairing. The kernel's identity joins the scope-set owner version (`rederive.SCOPE_SETS_OWNER_VERSION`, read by `vault_store/scope_pass.py`). A change of kernel therefore re-derives the vault's scope rows, so stored rows and reads never come from two kernels.

The kernel differential test (D13) holds the two kernels equal. Python's kernel is deleted when the companion becomes a required dependency, in a later change.

Write-only rules (`connector_boundary.py`, the write path) stay in Python until writes move.

**Why one kernel now.** Python's scope pass writes `page_scope_set` from the same evaluation that the read path runs again (`vault_store/scope_pass.py`). Two implementations would disagree on that evaluation. Calling the child over the pipe instead would cost several GIL handoffs for each write check. Write checks run per target, per planned effect and per scope-pass batch, so an import makes many of them. It would also tie saves to the child's health.

**What this reverses.** The earlier D5 of this change, and the `move-store-hot-paths-to-rust` proposal, kept governance in Python. The owner has reversed that rule: read governance moves to Rust under parity.

**What this amends.** `move-store-hot-paths-to-rust` D1 allows a PyO3 module that opens no SQLite, and requires it to release the GIL for its whole call. A short pure call would spend more on releasing and taking back the GIL than on its work. So a bounded pure kernel call may hold the GIL (I7). Every other rule of that D1 stands.
- **The bound.** A call that holds the GIL evaluates at most `governance_kernel.gil_batch_max` items (default 64, the scope pass's batch size). Membership calls are batched to that size.
- **Larger batches** release the GIL for the whole call.
- **A check.** A benchmark test fails when a call at the cap exceeds 1 ms on CI's runner.

**Lazy lookups become data.** `membership.evaluate_subject` and `page_admission.subject_scopes` take the vault root and look up state lazily (`state_paths.pinned_lookups`, `governance/admitted_view.py`). Before the kernel moves, the caller gathers those facts and passes them in. A kernel that needs a lookup in the middle of a call would need a callback, and the kernel has none.

**Safety of the crate.** `panic = "unwind"` with the panic caught at the boundary, no `unsafe`, and fuzzing of policy compilation. A release check fails when the shipped kernel module links any `sqlite3_` symbol.

**The backstop.** Until the cut-over, Python's final release check (the terminal release filter in `governance/egress.py`) runs on every packet that Rust serves. The backstop runs its own fact gathering and packet checks, so it tests the child's reading and assembly, not only the kernel. The backstop reads at the child's revision (D13). What the backstop releases is what the caller gets. Any item that the backstop removes counts as a governance diff.

**The end state.** The read governance lives once, in the kernel. Python's writes reach it through the PyO3 module, without a second copy.

**The cut-over.** The cut-over removes the backstop for one operation. It happens only after all of these hold:
1. The governance-plane change (D16) has shipped.
2. Restricted-caller parity has passed (D13).
3. The operation has served on `rust` for 14 consecutive days, and the backstop removed nothing in that time.

Removing the backstop is a live change, and it needs the owner's go.

Alternatives considered:
- **Python reaches governance through the child's pipe.** Rejected: GIL handoffs on every write check, and saves tied to the child.
- **Two implementations kept in step by tests, as the end state.** Rejected: the scope pass and the read path would still evaluate the same facts twice.

### D6. Vector, unit and CLIP reads

The child reads the vector, unit and CLIP sidecars itself (D2) and holds their matrices.

**Freshness: no read waits for a load.** For each query, the child:
1. Checks the sidecar token, the policy identity and the space identity.
2. When it holds that exact token, queries it.
3. For chunks and CLIP only: when it lags within today's catch-up bounds (`CATCHUP_MAX_*`), queries with the stale paths masked, as `require_resident_matrix` does today. It catches up off the request path.
4. Otherwise reports the lane as `cold` or `lagging`, and loads off the request path.

**Units are served only at the exact token.** Unit coverage and the unproved set must match the read token, so a unit read runs only when the child holds that exact token. Otherwise the lane reports `lagging`.

**Behaviour change, named.** Today unit and CLIP reads catch up or load on the request thread. On a Rust engine a cold or lagging index makes its lane report it while the child loads. A sweep that cannot read reports `not_checked` with a reason, never an empty result.

### D7. Request reads first, with a progress floor for worker reads

The child runs two queues on one bounded thread pool, and each frame header carries its class.
- **Order.** A queued request read runs before a queued worker read. Worker reads come from warm-up, index loads and the sweeps.
- **Progress floor.** A worker read that has waited 2 seconds takes the next free pool thread, whatever requests are queued.
- **The frame reader.** The frame-reader thread never runs a read. It answers pings and `release_store` itself.

### D8. Supervision, faults and the cold fallback

Only the managed serving process (`readiness.runtime_managed()`) starts or uses the child.

1. **Handshake.** As D2 states. A failed handshake is a fault.
2. **Liveness.** The parent pings every 5 seconds. The child's frame-reader thread answers. A ping with no answer within 10 seconds kills the child.
3. **Faults.**
   - These count as faults: an exit, a protocol error, a failed handshake, an unanswered ping, an unacknowledged `release_store`, and a stalled pool. The ping reply carries the child's completed-read count and the age of its oldest queued read. When reads are queued and the child reports no completed read for 30 seconds, the pool counts as stalled.
   - These do not: a `stage_unknown` reply, a missed deadline, and a reply that Python discards. A missed deadline can come from Python's own reader thread waiting for the GIL. Counting it would restart a healthy child.
4. **Restart.** After a fault, the parent restarts the child after `backoff.capped_doubling(2.0, 300.0, …)`, as the media worker does. While the child is down, each Rust operation runs on Python with the reason `child_down`.
5. **Fallback.** Three faults within 10 minutes switch the affected vaults to `python`.
   - A fault that one vault's frame caused switches only that vault.
   - The switch holds until the setting is written again or the service restarts.
6. **The cold fallback.** On a switch, the child drops the vault before Python loads anything. Python then loads lazily, as it does today.
7. **Stop.** At a managed stop, the parent closes the child's input, then terminates and kills it after a grace period.

### D9. Visible fallback, degradation and status

**Fallback is visible.** Every response that a Rust engine should have served, and Python served, names the engine and the reason in its diagnostics part and in the call-ledger entry. The reasons include `tokenizer_mismatch`, `version_mismatch`, `unicode_version`, `revision_skew`, `child_down`, `faults`, `not_installed` and `deadline`.

**Degradation.** A lane that the child cannot serve in time degrades as a budget skip does, with today's statuses and a reason: `cold`, `lagging`, `deadline` or `fault`.

**Status.** `resource_status.collect()` gains `caches.read_core`, which `evermatter status` and the terminal UI show.
- **Per vault and operation:** the setting, the engine in use, the fallback reason, and the served and fallen-back counts.
- **Per child:** its pid, faults in the window, restarts, and its SQLite version.
- **Per index:** the held token, rows, bytes and lag, and the lexical term-store bytes against their budget.

A value that cannot be read shows as unknown, never as zero.

### D10. The per-vault settings

**`read_engine`.** The machine config's `read_engine` maps `state_paths.vault_state_key()` to an engine, as this branch already ships. This change adds `shadow` beside `python`, `rust` and `oracle`, and lets an entry name an engine per operation.

**`governance_kernel`.** A second map, with the same key, holds `python`, `shadow` or `rust` for each vault (D5). It applies to the whole vault, reads and writes alike.

**Rules for both.**
- A missing entry means `python`. An invalid value reads as `python`, and status names the reason.
- Validation rejects a `read_engine` `rust` entry for any operation of a vault whose `governance_kernel` is not `rust` (I2). The vault then reads as `python` for that operation, and status names the reason `kernel_not_rust`.
- On an installation without the companion, a `rust` or `shadow` value reads as `python`, with the reason `not_installed`.
- The reader memoises the values by the file's signature. A change takes effect without a restart. A `governance_kernel` change also re-derives the scope rows (D5).
- `EVERMATTER_READ_ENGINE` overrides `read_engine`, for tests, drills and the both-engine runs of D13.

**Who honours them.** Only the managed serving process honours a `read_engine` value other than `python`. A one-shot command reads through Python. `governance_kernel` applies in every process, so that a one-shot write uses the vault's kernel too.

**Switching back.** Switching `read_engine` back to `python` needs no data conversion, because the child holds only derived state. Switching `governance_kernel` back re-derives the scope rows.

### D11. Memory

The release compares the resident memory of the serving process plus the child with Python's alone (D15). The models and the vectors cost the same in either engine. The gain must come from Python's objects and fragmentation.

- When every index-reading operation of a vault serves on `rust`, the child holds that vault's indexes and Python's whole-index load seams refuse for it. Before that point both may hold a copy, and status shows each.
- In `shadow` both engines run, so both hold their indexes. Shadow's memory is reported, not gated.
- Named copies that stay in Python: `sensed_model`'s cosine cache, the claims matrix, the projection runtime's projected indexes and `recall_migration`'s shadow index.

### D12. Packaging, release and CI

**The companion.** The child ships as the binary of a companion distribution, `evermatter-native`, built by maturin with `bindings = "bin"`.
- **Wheels:** manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64.
- **Pinned, not an extra.** The managed install and the images install `evermatter-native==<exomem-release>` only when a published wheel matches the platform, and never from source. The handshake accepts only the exact build. Without the companion, a Rust setting serves on `python` with the reason `not_installed`.
- **The release.** `build-artifacts` gains a per-platform matrix for the companion, under the release's rules for recovery, attestation, qualification and licence notices.

**The kernel module.** The PyO3 kernel module ships in the companion wheel, beside the child binary. The main distribution stays a pure wheel and keeps Python's own kernel for vaults on `python` and for installations without the companion (D5). A release check fails when the module links any `sqlite3_` symbol.

**CI.**
- **Rust builds only for crate changes.** CI builds the crates, with a cached cargo build, only when a pull request changes files under `native/`. That run also runs `cargo test`, `cargo clippy` and the both-engine tests of D13. Every push to `main` runs them too.
- **The paired-change check is pure Python.** A data file lists each ported Python module and its Rust counterpart. A pure-Python test fails when a pull request changes a listed module and not its counterpart. It reads paths only and builds no Rust. So another programme's governance change builds Rust only when it pairs the Rust change.
- **Until the cut-over,** the paired-change test also runs as a merge check.

### D13. Proof

**Both engines on the command-driving tests.**
1. List the existing tests that drive activation, and later search, through a command and can reach the engine. Tests that import governance modules directly are not on the list.
2. Run the list on `python` and on `rust`.
3. Each Rust run asserts, from the client's per-operation counts, that the child served every read. A fallback to Python counts as not served, so a test cannot pass on Python alone.
4. Each run also compares the writes of D17: the receipt events and the due-state claims, across multi-turn sessions, not only the packets (I1).

**Parity scope by phase.**
- **Phase 1:** the owner caller, with every governance input that its path reads: tombstones, the Records that owner activation reads, and the caller's purpose.
- **Phase 2:** restricted callers and authorisation sessions. Their parity is a Phase 2 gate, proven the same way.

**The kernel differential test.** It runs Python's kernel and the Rust kernel on the same inputs, across policies, scope sets, audiences and purposes, and requires equal outputs. It runs before any Python function becomes a wrapper.

**The turn set.**
- The turns are synthetic. They are written from a store copy's own titles and topics, plus hostile turns: an unexpected request, a question about the system, a refusal, an empty turn and mixed scripts. No real turn is logged. The call ledger holds turns only as a length and a sha256.
- Both engines run every turn on one store copy, in multi-turn sessions, so that continuity, due-state claims and session marks carry from turn to turn.
- Each diff becomes a fingerprint: the stage, the first diverging position and the length delta. Fingerprints are grouped by kind. The writes of D17 are compared as events, in the same way.
- The bar is no governance diff and no release diff. A vector diff inside D4's tolerance is its own kind and does not count against the bar, unless it changes which items are released (I8).

**One revision (I4).** The request frame carries Python's `snapshot_identity` (`vault_store/read.py`), the store revision of the request's snapshot.
1. The child checks its own transaction's revision against it.
2. On a mismatch, Python refreshes its snapshot and sends the request once more.
3. A second mismatch is reported as `revision_skew`. The request runs on Python, and the fingerprint has its own kind.

`revision_skew` is counted and is not a governance diff. A parity run, a shadow window or a gate run is invalid when `revision_skew` exceeds the cap `read_core.revision_skew_max_share` (default 1% of its requests). The backstop reads at the child's revision.

**A fix must prove itself.** A fix for a diff kind passes only with:
- a test that fails on the old code;
- a blind review that the fix ports Python's behaviour.

A matching output alone does not pass.

**Store-access drills.**
- A `TRUNCATE` checkpoint while the child reads.
- A takeover adoption while the child is connected.
- A lexical sidecar replacement, on Linux and on Windows, by a publisher in the serving process and by a publisher in another process.
- Child reads during ingestion, to measure WAL growth.

**The tokeniser test.** Every NFKC-casefolded word made of letters, numbers and marks tokenises to itself under `_FTS_TOKENIZE`, on the child's SQLite and on CI's.

**The `oracle` engine** stays for drills and tests. It bounds what any index engine can give.

### D14. The Phase 1 gate

**The instrument.** Phase 0 builds a live-shaped instrument. Its graph, collections, units and catalogue sizes match the proportions of a real store. Its thread CPU per activation is within twice the real clients' median. The existing contention drill corpus is not live-shaped, so it does not serve as the instrument.

**The baseline** is the best Python path, and it includes the caching change. The gate does not run before that change has shipped. It also includes the process split where that has shipped.

**Conditions (I5).** The gate runs warm, after every index has loaded, under representative background load: the ingestion, warm-up and maintenance passes that a real service runs. Both engines run under the same load, in paired repeats.

**Served lanes.** A degraded or refused lane counts as not served: `cold`, `lagging`, `deadline` or a fallback. Each lane's served share on Rust must equal its served share on Python, so degrading a lane cannot buy speed. The gate's packets must also pass the turn-set bar of D13.

**The figures.** On the instrument, the gate compares whole-path Rust with Python on request CPU, process CPU, p50 and p95 wall time, and resident memory.
- `k` = Python's request CPU ÷ (the child's CPU + the Python CPU that remains on the request).
- The Python CPU that remains includes framing, the encoder, the backstop, the writes of D17 and the MCP surface.
- Process CPU counts the serving process plus the child, against the serving process alone on Python.
- Resident memory counts the serving process plus the child, against the serving process alone on Python.

**The bar.** Phase 2 starts only when:
- `k` is at least 3;
- activation p95 on Rust is at most 0.7 times the baseline's p95;
- process CPU per request on Rust is at or below the baseline's;
- total resident memory on Rust is at or below the baseline's.

A fresh evaluator re-derives every figure from the run files. When the gate misses, the programme stops, and the owner decides.

### D15. Shadow and rollout

**Shadow.** In `shadow`, Python serves the reply and the child runs the same request beside it on the owner's managed service.
- A private diff log in the state directory keeps fingerprints and timings only, for reads and for the kernel shadow of D5. It holds no turns and no bodies. It rotates at the cap `read_core.diff_log_max_bytes` (default 64 MiB).
- A `reserved_paths` descriptor registers the log as rebuildable, so the backup skips it.
- One agent works each new diff kind, under D13's fix rule.
- Starting shadow adds a process and store reads to the live service. It is a live change, and it needs the owner's explicit go.

**Serving.** Each operation moves from `shadow` to `rust` on its own.
- The release p95 comes from shadow timings on every call, not from a traffic share, so a vault with few calls still gives a full sample.
- The release needs Rust to meet the bar of D14 on shadow timings: `k`, p95, process CPU and resident memory.
- An operation moves to `shadow` or `rust` only on a vault whose `governance_kernel` is already `rust` (I2). The kernel switch comes first, with its own shadow window.
- Each switch to serving needs the owner's explicit go at that time.
- The switch back is instant: set the operation to `python`.

**The memory loop.** Review findings become rules in `AGENTS.md`, lints and drift tests, so the next port does not repeat them.

### D16. What this change leaves to other changes

- **The governance plane in the store.** `_Governance`, `_access.yaml` and the connector-boundary requirement stay files in this change, as `make-vault-store-canonical` D1 keeps them. A separate change moves them into store rows. Phase 2's fully off-filesystem state depends on it. The Phase 1 spike does not.
- **State with no store equivalent, until then.** The governance-plane files, the due-state JSON, the time-zone file, the store mode manifest and the `ReadScope` proof stay with Python. Python already loads them for each request, and it sends what it loads in the request frame, as input data to the kernel. The child ports no file-reading code that the governance-plane change would delete.
- **Writes.** A later change moves writes to Rust on the same store layer. The child's store access is designed for both directions, but this change opens nothing for writing.
- **Caching.** The parallel caching change owns Python caches of repeated work.

### D17. The child never writes; Python makes every write from the child's intents

**The invariant (I1).** The child opens nothing for writing. Every write that a Python request makes today still happens, once, with identical content, and Python makes it.

**The shape.** The child's reply carries each write as data: receipt evidence and write intents. Python performs them after the backstop, through today's writers. In `shadow`, Python serves and writes from its own path, and the child's intents are compared, never applied.

**Writes on the activation path today:**
- the disclosure receipt at the boundary (`egress.emit_boundary_receipt`, in `commands.op_activate_context`);
- the receipt for each refused unit (`egress.classify_units`);
- the vocabulary-delta due-state claim (`vocabulary_delta`, `due_state.claim`), both on delivery and on an empty compare;
- the served-context row (`egress._record_served_activation`, `served_context.finalize`);
- the selection heat for picked anchors (`working_set_heat.note_selection`);
- the session's last served thread (`working_set_heat.note_session`);
- a skill invocation (`skills_extension`, `served_context.record_invocation`);
- background build requests and warming notes (`working_set_runtime._schedule_build`, `build_record.note_warming`);
- the call ledger entry (`query_log.log_activation_call`), which the MCP surface writes and keeps.

**Writes on the search path today:**
- the disclosure receipts of `find` and `ask_memory`;
- the call ledger entry (`query_log.log_find_call`);
- read selection heat where a page is read (`working_set_heat.note_selection`).

**The census is a test, not this list.** A Phase 1 task records every write that a Python activation and search make, through the writers' own seams, and compares it with the child's intents. A write missing from this list fails that test.

## Risks / Trade-offs

- **The port is large.** Governance alone is a large Python package. → Phase 1 covers one caller and one operation, and the gate stops the programme before the full port.
- **Matching tests are not matching behaviour.** Tests can pass while real inputs differ. → The turn set and shadow compare whole packets, and a fallback never counts as served.
- **A second reader on the store.** → The child's read is pinned and bounded as a Python read of the same kind (D2), `sqlite3_interrupt` ends it at the bound, and the drills of D13 test checkpoints, adoption and WAL growth.
- **The child's SQLite differs.** → The tokeniser probe of D2 falls back visibly on any token difference.
- **A second process.** It adds memory, a supervisor and a failure mode. → The child starts only for Rust vaults in the managed service, and the fallback is cold.
- **Kernel packaging.** One maturin wheel that holds both the binary and the extension is unverified. → Task 2.5 proves it before the release. Python's kernel serves every installation without the companion.

## Migration Plan

1. Finish Phase 0: the instrument and the baseline.
2. Extract the kernel and pass the kernel differential test.
3. Build the Phase 1 child for owner activation, with every vault on `python`.
4. Pass the both-engine tests and the turn-set bar, then run the gate.
5. Only when the gate passes: Phase 2.
6. With the owner's go, set the vault's `governance_kernel` to `shadow`, then to `rust`. The scope rows re-derive under the Rust kernel.
7. With the owner's go for each step, move each operation's `read_engine` to `shadow`, then to `rust`.
8. Undo: set the operation's `read_engine` to `python`. The child drops the vault, and Python loads lazily. Setting `governance_kernel` back to `python` re-derives the scope rows.

## Open Questions

1. **The Phase 0 instrument.** A copy of a real store, or a generated vault with matching proportions. The owner decides.
