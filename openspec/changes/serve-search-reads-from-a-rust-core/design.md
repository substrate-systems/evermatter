## Context

This design is Phase 1 of moving Evermatter's read path to Rust. It answers one question: does a Rust child that serves owner `activate_context` end to end beat the best Python path, without changing who decides governance? Later work is written after the gate answers, with the spike's evidence (see "Follow-up change").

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
- This change's earlier D5 kept every governance decision in Python. In Phase 1 the child ports the read-side decisions, and Python's backstop still decides what is released (D5).

## Goals / Non-Goals

**Goals**
- A Rust child serves owner `activate_context` from turn in to packet out, reading the store read-only.
- Exact parity with Python on governance, release and writes, proven on both engines and on a synthetic turn set.
- A measured gate that decides whether the follow-up change is written.

**Non-Goals**
- **Who decides governance.** The stored scope rows stay as Python's kernel writes them today. Python's backstop decides every released packet.
- **Writes.** Ingestion and every write stay in Python.
- **Models.** The encoder, reranking, OCR, ASR and media stay in Python.
- **Every item in "Follow-up change".**

## Invariants

Each invariant applies on every path in this change's scope, not only on the path where it was found.

- **I1. The child never writes.** Every write and every piece of request state that a Python activation leaves today still happens, once, with identical content. Python makes it, after the backstop decides. This holds on the served, deadline, fault, late-reply and abstention paths. No request records both withheld and released for one path, and no outcome is written twice (D17).
- **I2. Who decides governance does not change.** The child reads Python's stored scope rows as they are. It ports the read-side decisions exactly, and Python's final release check runs on every packet that the child serves (D5).
- **I3. Every child read is pinned and bounded.** A request read is pinned as the Python read of the same kind is, within the request budget. A load or a vector catch-up is pinned by the parent, through `load_begin` and `load_end`, within a load budget. The child runs no sweep and no other read (D2, D6).
- **I4. One input identity.** The child and the backstop read every input at the generation that Python's request names, or the request reports `revision_skew` and names the input. Vector lanes follow Python's catch-up rule instead (D6, D13).
- **I5. The gate measures the same work.** Both engines run warm, under the same background load, with Rust serving at least the lanes that Python serves. `k` compares request CPU only, so background load sits on neither side of the ratio (D14).
- **I6. One tokeniser behaviour per process pair.** The child's tokeniser behaviour equals the serving process's (D2, D4).
- **I7. A release difference is a release diff.** Any difference, inside a stated tolerance or not, that changes which items are released counts as a release diff (D4, D13).

## Decisions

### D1. One supervised child, framed messages over inherited pipes

The managed serving process starts one read child, lazily, when the first vault resolves to `rust` (D10). The child serves every such vault. It runs at normal priority, because it serves the request path. It starts with an allowlisted environment, as `sensor_worker` does, and takes its CPU thread count from `runtime_resources.resolve_policy()`.

**Transport.** Messages travel over the child's inherited standard input and output, on every platform. Each frame is:
- a big-endian `u32` header length;
- a JSON header `{id, op, vault, …, blocks[]}` of at most 64 KiB;
- the binary blocks that the header lists.

A block is one of these kinds:
- `u32`, `f32` or `f64` little-endian arrays;
- `bytes`, an opaque byte string;
- `strs`, a list of byte strings with `u32` lengths.

Paths, turns and texts cross only in byte blocks, never in the header. Paths are encoded as UTF-8 with `surrogatepass`. The child treats them as opaque bytes. Byte order equals code point order, which is today's tie-break order.

**Frame size and staging.** A frame stays at or under 4 MiB. A larger message is staged: `begin`, any number of `part` frames, then one `commit`. Each `begin` carries a stage id that Python allocates, so stages from different request threads interleave safely on one pipe. The child discards an uncommitted stage 60 seconds after its last frame. It replies `stage_unknown` to a `part` or `commit` that names no open stage, which is an ordinary reply, not a fault.

Only the parent holds the pipes, so they need no name and no ACL. End of file tells the child that its parent has gone.

**Load frames.** The child sends `load_begin {load_id, file}` before a load or catch-up reads, and waits for the parent's acknowledgement. It sends `load_end {load_id}` when the read ends. The parent can send `load_interrupt {load_id}`, which the child's frame reader acts on (D2).

**Schema.** One schema file, `native/read-core/protocol.json`, defines every operation, header field and block. The Rust and Python bindings each load or generate from it, and a test fails when either binding drifts.

**Python side.** One writer lock serialises frames, so a request waits behind at most one frame. One blocking reader thread matches replies to futures by `id`, because Windows cannot select on anonymous pipes. Each future waits at most until the child's interrupt point plus the reply grace (D9).

**What crosses per request.**
- **In:** the turn, the caller's binding and purpose, the encoder's query vectors, the input generations of D13, the deadline inputs of D9, and the state that has no store equivalent (D16).
- **Out:** the packet, the write intents of D17, and the child's per-stage spans with its thread CPU for the request.

Everything else the child reads from the store (D2).

**The frame-state cap.** The state of D16 crosses up to `read_core.frame_state_max_bytes` (default 16 MiB, staged across frames). A request whose state exceeds the cap runs on Python with the reason `frame_state_over_cap`, and counts as not served.

Alternatives considered:
- **A Unix socket or a Windows named pipe.** Rejected: a rendezvous name needs an ACL and cleanup, and the parent already holds the child's pipes.
- **gRPC or Cap'n Proto.** Rejected: a code generator and a second runtime for one local client.
- **The read path as a PyO3 module.** Rejected: it would load a second SQLite library into the serving process (`move-store-hot-paths-to-rust` D1).

### D2. The child reads the store directly, read-only

The child opens the store and every SQLite sidecar that owner activation reads: the lexical sidecar, the vector sidecars, the context catalogue and activation index sidecars, and the Records store. It never writes (I1, D17).

**Why not stream rows from Python.** A cold activation reads catalogue rows, resolver entries, lexical candidates and page bodies. CPython's `sqlite3` releases and takes back the GIL on every step, and builds a Python object for every row (`runtime_resources.py`). Streaming would keep exactly the per-row cost that this change removes.

**How the child opens a file.**
- `mode=ro` and `PRAGMA query_only`, from a small pool of connections per file.
- One short read transaction per file for each request, opened after the request's commit frame and closed before the reply. A transaction never spans requests.

**Pins and bounds (I3).** Each child read is pinned and bounded as the Python read of the same kind is.
- **Snapshot reads of the store.** A Python snapshot read takes `connection.pinned_read` (`vault_store/read.py`, `snapshot`), not a reader-gate slot. The store thread's WAL bound names the oldest pin. So the waiting Python request thread holds `pinned_read` for the child's read, under a fixed holder label.
- **Records reads.** A Python Records read takes a reader-gate slot (`take_store_read`, or `take_reserve` for a short internal reader). So the request thread takes the same slot for the child's Records read.
- **The bound.** Every request read ends at the child's interrupt point (D9). The child then calls `sqlite3_interrupt` on its connections and sends its interrupt reply.
- **A pin outlives a missing reply, within a bound.** When Python falls back without a reply, the request thread hands its pin and slot to the reader thread. The reader thread releases them when the request's reply arrives or the child exits. So no child read runs without its pin. The `no_reply` bound of D8 makes the child exit in bounded time.
- **Every child exit releases all kept request state.** On any exit, crash, kill or stop, the reader thread fails every open future and releases every request's pin and Records slot. Python drops every request's parked reply, kept `path_outcomes` and released set, and its open stage ids.
- **Loads.** The child starts index loads and vector catch-ups (D6) on its own loader thread, so no request thread holds their pin. The parent holds it instead:
  1. On `load_begin`, the parent's reader thread enters `pinned_read` for the file under the holder label `read_core.load`, then acknowledges. The child reads only after the acknowledgement.
  2. On `load_end`, the parent leaves that `pinned_read`.
  3. At `read_core.load_budget_seconds` (default 120), the parent sends `load_interrupt`. The child calls `sqlite3_interrupt` on the load's connection, sends `load_end` and reports the lane `load_failed`.
  4. When the child faults or exits, the parent leaves every load pin that it holds for the child.

**The earlier D2's four reasons, answered.**
1. **Checkpoints.** An open reader blocks the `TRUNCATE` checkpoint under `busy_timeout=0` (`collection_store/connection.py`). The pin makes every child read visible to the store thread's WAL bound, as a Python snapshot read is. The reader gate closes to new slots while the truncating copy runs, and a child Records read waits for it as a Python one does.
2. **Replaced files.** A writer takeover's settlement installs the replica over the store file under `closed_for_copy`, which requires that no reader holds it open (`collection_store/admission.py`). The lexical sidecar detects replacement by `(st_dev, st_ino)` and publishes under a cross-process lock (`lexstore.py`).
   - The child reopens a file whose identity has changed.
   - Before an adoption or a replacement, Python sends a `release_store` frame. The child closes its connections to the file and acknowledges within `takeover.SETTLE_DRAIN_SECONDS`. Without the acknowledgement, the supervisor kills the child (D8).
   - On Windows, `os.replace` fails while any process holds a handle to the target. A pooled child handle can therefore make a sidecar publish fail. `release_store` covers every publisher in the serving process. The drill of D13 tests a publisher in another process.
3. **Guards.** `store_guard.py` is not a security boundary. Leases, claims and mutation locks are write authority, so a reader needs none of them. The child ports the read readiness checks: `derived_behind`, `rows_behind` and `require_current_parser` (`vault_store/read.py`). It takes `reserved_paths` as data, never as a second copy in Rust.
4. **SQLite parity.** Two processes on one WAL is normal SQLite use. The hazard that `move-store-hot-paths-to-rust` D1 names is two SQLite libraries in one process. D4 states what the child must match.

**Handshake.** Within 5 seconds of start, the child reports its schema hash, its build, `sqlite_version()` and its compile options.
- A schema or build mismatch serves every vault on `python` with the reason `version_mismatch`.
- **The tokeniser probe (I6).** The probe text holds every assigned code point of the serving process's Unicode tables, in runs. The child and the serving process each run it through every FTS5 tokeniser that the store uses (`unicode61`, `trigram`, `ascii`), and through `bm25.tokenize` or its port. Each side reports a digest of the tokens. Any mismatch serves every vault on `python` with the reason `tokenizer_mismatch`. A missing feature fails the probe the same way.
- **What the probe does not claim.** The probe compares the child with the serving process. An index that an older SQLite built can already differ from the serving process's tokeniser today. That exposure exists on Python too, and this change does not close it.

**What this removes.** The earlier vector feed goes: the 512-row batches, the staged loads and patches, the `stale_base` reply and the lexical `need_rows` and `need_texts` exchange.

Alternatives considered:
- **Python streams the rows.** Rejected above.
- **A long-lived read transaction.** Rejected: it would hold the WAL open across checkpoints.
- **A reader-gate slot for every child read.** Rejected: snapshot reads take no slot in Python, and the slots are sized for Records reads.

### D3. Lexical statistics are content-addressed inside the child

The child moves today's admitted-statistics algorithm into Rust and reads its inputs itself, within the request's transactions.

- **The term store.** For each `(path, identity)` pair, the page's token count and its term counts. The identity alone is not enough: the stemmed text also reads the page path, so two pages with the same bytes, or a renamed page, have different texts under one identity. The child splits the stemmed text exactly as Python's `str.split()` does.
- **Statistics entries.** Each holds an admitted corpus: its pages with their identities and row attributes, the postings, the page lengths and the Okapi figures. An entry is keyed by today's fingerprint over the admitted rows' path-and-identity frames, and by a digest of the row attributes that the identity does not cover (`rowid`, `in_kb`, `in_vault`, `carried`, the navigation flag and the status label).
- **Bounds.** At most 4 statistics entries per vault, as `_ADMITTED_STATISTICS_MAX`. One term store per child holds every vault's terms, up to `read_core.term_store_max_bytes` (default 256 MiB). It evicts the least recently used identity that no held entry references. Status shows the cap and the bytes in use.

The `(path, identity)` pair changes with the text, and the keys cover every other input. So a cached entry can only serve the snapshot that it matches.

### D4. Exact read parity

The child ports exactly what Python does. Where a Python result depends on a library, the child reproduces that library's result.

- **The tokeniser (I6).** The child ports `bm25.tokenize`, including its Snowball stemmers. The handshake probe of D2 compares the port with Python's at every start.
- **Okapi.** The scorer reproduces `rank_bm25` 0.2.2 in `f64` with the same order of operations. The idf floor averages over the admitted vocabulary in first-seen order. The token list keeps its order and its duplicates.
- **FTS5.** The child's SQLite must tokenise as the serving process's does with the store's tokenisers: `unicode61 remove_diacritics 0` with the categories `L* N* Co M*` (`lexstore._FTS_TOKENIZE`), `trigram` with `case_sensitive 1`, and `ascii` with `detail=none`. It also needs `bm25()` and `json_each`.
- **Records expression functions.** The Records store has expression indexes on two Python functions: `exomem_native_operand_v1` (`collection_store/native_operands.py`) and `exomem_title_fold_v1` (`collection_store/title_fold.py`). The child registers bit-exact Rust ports under the same names. Title folding depends on the Unicode version of `unicodedata`. When the version recorded for the store differs, the request runs on Python with the reason `unicode_version`.
- **Vectors.** numpy's BLAS and Rust sum products in different orders, so vector scores can differ in their last bits.
  - Scores agree within `1e-5` absolute on unit-normalised vectors.
  - Order agrees except among results whose scores lie within `1e-5` of each other.
  - A threshold cut can flip only for a score within `1e-5` of the threshold.
  - A difference inside the tolerance that changes which items are released counts as a release diff (I7).
- **Registries as data.** Registry behaviours, roles and learned cues come from the store's registry rows, never from constants in Rust.

Lexical, governance and release results stay exact.

### D5. Governance: the child ports the read-side decisions, Python's backstop decides

**Who decides (I2).** This change does not move governance authority.
- The child reads the stored scope rows (`page_scope_set`) as Python's kernel writes them today.
- The child ports the read-side decisions that owner activation makes: admission, membership over the stored facts, scope-set levels, purpose narrowing and the release walk. Each port reproduces Python's result exactly, and parity proves it (D13).
- The child takes the policy, tombstones and other plane state that Python sends (D16). It compiles the policy from those bytes as Python does.

**The backstop.** Python's final release check (the terminal release filter in `governance/egress.py`) runs on every packet that the child serves.
- It reads at the child's input generations (D13).
- What the backstop releases is what the caller gets.
- Any item that the backstop removes counts as a governance diff.

**Lazy lookups become data.** `membership.evaluate_subject` and `page_admission.subject_scopes` take the vault root and look up state lazily (`state_paths.pinned_lookups`, `governance/admitted_view.py`). The child cannot call back into Python, so it receives those facts as data or reads them from the store.

**Safety.** `panic = "unwind"` with the panic caught at the frame boundary, no `unsafe`, and fuzzing of policy compilation.

### D6. Vector, unit and CLIP reads

The child reads the vector, unit and CLIP sidecars itself (D2) and holds their matrices.

**Loads and catch-up (I3).** The child runs no sweep and no warm-up beyond these loads:
- **A full load** at start-up, and when a sidecar has moved beyond the catch-up bounds.
- **A catch-up** when a sidecar has moved within the bounds. It ports today's bounded catch-up (`embedding_index`): it reads only the changed paths, within `CATCHUP_MAX_PATHS`, `CATCHUP_MAX_GENERATIONS` and `CATCHUP_MAX_ROUNDS`.

Each load and catch-up runs on one loader thread, under the parent-held pin and the budget of D2. A request that finds the matrix behind starts the catch-up or load, and never waits for it.

**A failed load retries with backoff.** A load or catch-up that fails or misses its budget retries after `MATRIX_LOAD_RETRY_SECONDS` (5 s), doubling to at most 64 times that, as Python does. Until a retry succeeds, the lane reports `load_failed`, and status shows the failure and the next retry time.

**The vector catch-up rule replaces an exact token (I4).** For each vector query, the child reads the sidecar token in its own transaction and applies Python's rule:
1. When the matrix holds that token, the child queries it.
2. When the change log names every changed path within the catch-up bounds, the child serves a masked view, as `_serve_lagging` does: changed paths' rows are masked, and the lane reports `lagging`.
3. Otherwise the lane reports `cold`, and the child starts a full load.

A vector token difference is therefore never a `revision_skew`.

**Units are served only at the exact token.** Unit coverage and the unproved set must match the read token, as on Python.

**A degraded lane is a diff.** A `cold`, `lagging` or `load_failed` lane counts as not served unless Python reports the same state for the same request. Parity records a difference as a diff kind named for its reason: `lane_cold`, `lagging` or `load_failed`.

### D7. Request reads run before loads

The child runs one bounded thread pool with two queues, and each frame header carries its class.
- **Order.** A queued request read runs before a queued load.
- **Progress floor.** A load that has waited 2 seconds takes the next free pool thread, whatever requests are queued.
- **The frame reader.** The frame-reader thread never runs a read. It answers pings and `release_store` itself.

### D8. Supervision, faults and the cold fallback

Only the managed serving process (`readiness.runtime_managed()`) starts or uses the child.

1. **Handshake.** As D2 states. A failed handshake is a fault.
2. **Liveness.** The parent pings every 5 seconds. The child's frame-reader thread answers, and it never runs a read. A ping with no answer within 10 seconds kills the child.
3. **Faults.**
   - These count as faults: an exit, a protocol error, a failed handshake, an unanswered ping, an unacknowledged `release_store`, and a stalled pool. The ping reply carries the child's completed-read count and the age of its oldest queued read. When reads are queued and the child reports no completed read for 30 seconds, the pool counts as stalled.
   - A request with no reply by its interrupt point plus `read_core.reply_grace_ms` (default 500) is a `no_reply` fault (D9). The grace absorbs Python's reader thread waiting for the GIL. This fault counts toward the fallback window of step 5. It does not restart the child at once, so a late reply can still arrive.
   - **The `no_reply` bound.** When a `no_reply` request still has no reply at its request budget plus `read_core.load_budget_seconds`, the supervisor kills the child, whether or not it answers pings. The restart path closes the child's handles. The reader thread then releases the request's pin and Records slot, and Python drops the request's kept `path_outcomes` and released set (D17).
   - These do not count: a `stage_unknown` reply, an interrupt reply within the grace, and a reply that Python discards.
4. **Restart.** After any other fault, or the `no_reply` bound, the parent restarts the child after `backoff.capped_doubling(2.0, 300.0, …)`, as the media worker does. While the child is down, activation runs on Python with the reason `child_down`.
5. **Fallback.** Three faults within 10 minutes switch the affected vaults to `python` until the setting is written again or the service restarts. A fault that one vault's frame caused switches only that vault.
6. **Stop.** At a managed stop, the parent closes the child's input, then terminates and kills it after a grace period.

### D9. Visible fallback, degradation and status

**Fallback is visible.** Every activation that `rust` should have served, and Python served, names the engine and the reason in its diagnostics part and in its call-ledger entry. The reasons include `tokenizer_mismatch`, `version_mismatch`, `unicode_version`, `revision_skew`, `frame_state_over_cap`, `child_down`, `child_unverified`, `faults`, `not_installed` and `no_reply`.

**Degradation.** Inside a request, a lane that misses its own lane budget degrades as a budget skip does on Python, with today's statuses and a reason: `cold`, `lagging` or `load_failed`.

**The request deadline keeps today's behaviour.** Python serves a budget-limited partial packet today, and the Rust path does the same.

**The guard keeps its time.** Python's stages stop early enough to leave the final guard its reserve (`context_task.guard_reserve`, at least `ACTIVATION_STAGE_RESERVE_SECONDS`). The child does the same:
- The frame carries every input that `_guard_reserve` reads outside the served items: the stage reserve (`ACTIVATION_STAGE_RESERVE_SECONDS`), the light recheck cost (`GUARD_LIGHT_RECHECK_SECONDS`), the recorded projection cost (from `principal.invocation_served()`), the guard ceiling (`_guard_ceiling`), and the caller's `full_source_access` bit (`egress.unrestricted_source_access(root, purpose)`). The bit decides whether the reserve charges method paths only or every distinct path.
- The child ports `context_task._guard_reserve` and computes the reserve over the items it will serve, as Python's stages do.
- **The interrupt point** is the request budget minus that reserve minus `read_core.reply_grace_ms` (default 500).

**The steps.**
1. At the interrupt point, the child stops its reads and sends its interrupt reply: the partial packet and the intents decided so far.
2. When the reply arrives within the grace, Python rechecks the plane identities and runs the backstop with the reserve that Python's guard gets today. It serves the packet as a budget-limited packet, and the diagnostics name the degradation `deadline`.
3. A plane mismatch at this point leaves no time to retry. Python does not serve the child's packet. It serves the request on its own path with the reason `revision_skew`.
4. The disclosure receipt comes from the packet that Python served, through the request's `finally` block (D17).
5. A `deadline` request is Rust-served, not a fallback. The gate counts it as degraded, so as not served (D14).
6. When no reply arrives within the grace, the request is a `no_reply` fault (D8). Python serves it on its own path with the reserve that remains.

In steps 3 and 6, Python has only the guard reserve and the grace left. Its own stages skip on the budget, so the packet is close to empty. The diagnostics name the reason.

**The call deadline.** Every Rust-path exit ends in Python's guard, which runs under `context_task._serve_until_the_call_deadline` as today. So no response outlasts the call's deadline by more than one stage reserve, the bound that Python has today.

**Status.** `resource_status.collect()` gains `caches.read_core`, which `evermatter status` and the terminal UI show.
- **Per vault:** the setting, the engine in use, the fallback reason, and the served and fallen-back counts.
- **Per child:** its pid, faults in the window, restarts, and its SQLite version.
- **Per index:** the held token, rows, bytes and load state, and the term-store bytes against their cap.

A value that cannot be read shows as unknown, never as zero.

### D10. The per-vault setting

The machine config's `read_engine` maps `state_paths.vault_state_key()` to `python`, `rust` or `oracle`, as this branch already ships. In this change, `rust` covers owner `activate_context` only. Every other operation and caller reads on Python.
- A missing entry means `python`. An invalid value reads as `python`, and status names the reason.
- The reader memoises the value by the file's signature. A change takes effect without a restart.
- `EVERMATTER_READ_ENGINE` overrides it, for tests, drills and the both-engine runs of D13. In Phase 1, `rust` serves only under this override (D12).
- Only the managed serving process honours `rust`. A one-shot command reads through Python.
- Switching back to `python` needs no data conversion, because the child holds only derived state.

### D11. Memory is reported, not gated, in Phase 1

The serving process keeps its own index copies, because every other operation still reads them on Python. So in Phase 1 both processes hold index copies, and total memory would compare an unfinished state. The gate reports resident memory of the serving process and the child, by owner where it can. The memory goal is gated in the follow-up change, once more operations move.

### D12. Build and CI

- **Where the child comes from.** In Phase 1 the child is built from the crate under `native/read-core/`. No release ships it.
  1. The serving process honours `read_core.child_path` only when `EVERMATTER_READ_ENGINE` is set. Without the override, a `rust` vault runs on Python with the reason `not_installed`.
  2. Before each launch, the supervisor checks the binary's sha256 against `read_core.child_sha256`. A missing or different digest runs every vault on Python with the reason `child_unverified`, and launches nothing.
- **Rust builds only for crate changes.** CI builds the crate, with a cached cargo build, only when a pull request changes files under `native/`. That run also runs `cargo test`, `cargo clippy` and the both-engine tests of D13.
- **Parity runs on this programme's schedule.** A scheduled workflow that this programme owns runs the both-engine tests on `main` nightly. Pushes to `main` do not run them, so the spike adds no load to the shared CI tier.
- **No wall-clock benchmark.** A CI check that needs a performance signal counts operations, such as statements stepped and rows read, never time.

### D13. Proof

**Both engines on the command-driving tests.**
1. List the existing tests that drive owner activation through a command and can reach the engine. Tests that import governance modules directly are not on the list.
2. Run the list on `python` and on `rust`.
3. Each Rust run asserts, from the client's counts, that the child served every activation, a `deadline` degradation included. A fallback to Python counts as not served, so a test cannot pass on Python alone. The fault drills below are the exception: they assert the fallback reason instead.
4. Each run compares packets, receipts, due-state claims and the other writes of D17 across multi-turn sessions (I1). The list includes the refusal and empty-turn tests.
5. The deadline tests run on both engines but do not compare whole packets, because the budget cuts each engine at a different point. On Rust each asserts the reason `deadline`, the receipts, and that the served packet is a subset that passed the backstop.

**Parity scope.** The owner caller, with every governance input that its path reads: tombstones, the Records that owner activation reads (`activation.subject_records_reserve`) and the caller's purpose.

**One input identity (I4).** The request frame names the generation of every input that the child reads, except the vector sidecars (D6):
- the canonical store revision (`snapshot_identity`, `vault_store/read.py`);
- the lexical catalogue's generation;
- the context catalogue and activation index generations;
- the Records store revision;
- the tombstone snapshot's marker revision (`TombstoneSnapshot.marker_revision`);
- the policy fingerprint (`Policy.fingerprint`);
- the `_access.yaml` fingerprint (`access.policy_fingerprint`);
- the connector-boundary requirement's snapshot digest (`connector_boundary.snapshot`).

The child checks the store generations when it opens its transactions. The plane state travels in the frame (D16), so the child reads exactly what Python sent.

**The backstop reads the same plane state.** Python runs the backstop inside the tombstone pin (`_PINNED_TOMBSTONES`, `governance/lifecycle.py`), set to the snapshot that it sent to the child. It runs under the policy object whose fingerprint the frame names. Before the backstop, Python rechecks the marker revision, the policy fingerprint, the `_access.yaml` fingerprint and the connector-boundary digest against the vault.

1. On any mismatch, Python refreshes its snapshot and sends the request once more, when the time left before the interrupt point allows it. Otherwise the request goes to step 2 at once.
2. A second mismatch runs the request on Python with the reason `revision_skew`. The fingerprint names the input that differed.

`revision_skew` is its own diff kind and is not a governance diff. Every parity run and gate run reports its skew rate. A run is invalid when the rate exceeds `read_core.revision_skew_max_share` (default 1%).

**The turn set.**
- The turns are synthetic. They are written from a store copy's own titles and topics, plus hostile turns: an unexpected request, a question about the system, a refusal, an empty turn and mixed scripts. No real turn is logged. The call ledger holds turns only as a length and a sha256.
- Both engines run every turn on one store copy, in multi-turn sessions, so that continuity, due-state claims and session marks carry from turn to turn.
- Each diff becomes a fingerprint: the stage, the first diverging position and the length delta. Fingerprints are grouped by kind. Writes are compared as events in the same way.
- The bar is no governance diff and no release diff. A vector diff inside D4's tolerance is its own kind, unless it changes which items are released (I7).

**A fix must prove itself.** A fix for a diff kind passes only with:
- a test that fails on the old code;
- a blind review that the fix ports Python's behaviour.

A matching output alone does not pass.

**Store-access drills.**
- A `TRUNCATE` checkpoint while the child reads.
- A takeover adoption while the child is connected.
- A lexical sidecar replacement, on Linux and on Windows, by a publisher in the serving process and by a publisher in another process.
- Child reads, loads and catch-ups during ingestion, to measure WAL growth and the share of lanes served `lagging`.
- A child killed mid-request and a child that never replies, each asserting the fallback reason, Python's receipts, and the late-reply rule of D17.

**The `oracle` engine** stays for drills and tests.

### D14. The Phase 1 gate

**The instrument.** Phase 0 builds a live-shaped instrument. Its graph, collections, units and catalogue sizes match the proportions of a real store. Its thread CPU per activation is within twice the real clients' median. The existing contention drill corpus is not live-shaped, so it does not serve as the instrument.

**The baseline** is the best Python path, and it includes the caching change. The gate does not run before that change has shipped. It also includes the process split where that has shipped.

**Conditions (I5).**
- Both engines run warm, after every index has loaded.
- Both run under the same representative background load: the ingestion and maintenance passes that a real service runs.
- The repeats are paired and alternate their order.

**The figures.**
- **Request CPU.** `k` = Python's request-thread CPU per activation on Python ÷ (the child's request CPU + the request-thread CPU that Python still spends) per activation on Rust.
  - Python's remaining request CPU covers framing, the encoder, the backstop, applying intents and the MCP surface.
  - The child's request CPU is the sum of thread CPU over every child thread that worked on the request: pool threads and the frame reader's work on its frames. It excludes loads and catch-ups. The child reports it per request in its spans (D1).
  - The numerator omits store-thread work that Python does for the request, so `k` errs low.
- **Load CPU.** The child's CPU on loads and catch-ups, reported on its own and not part of `k`.
- **Process CPU.** The serving process's CPU plus the child's CPU over the run, divided by the activations served, on each engine. It includes the background load, which is why `k` does not use it.
- **Latency.** Activation p50 and p95 wall time.
- **Served share.** For each lane, the share of requests that it served. A lane that reports `lagging`, `cold` or `load_failed` counts as not served, in both arms, and so does a request degraded by `deadline`. Requests that ended as `revision_skew` are excluded from both arms.
- **Skew.** The `revision_skew` rate.
- **Memory.** Resident memory of each process, reported only (D11).

**The bar.** The follow-up change is written only when:
- `k` is at least 3;
- process CPU per activation on Rust is at or below the baseline's, under the same load;
- activation p95 on Rust is at most 0.7 times the baseline's p95;
- each lane's served share on Rust is at least Python's;
- the skew rate is at most 1%;
- the gate's packets pass the turn-set bar of D13.

A fresh evaluator re-derives every figure from the run files. When the gate misses, the programme stops, and the owner decides.

### D15. Shadow and rollout

Shadow, the diff log and rollout move to the follow-up change.

### D16. State with no store equivalent

`_Governance`, `_access.yaml` and the connector-boundary requirement stay files, as `make-vault-store-canonical` D1 keeps them. A separate change moves them into store rows.

Until then, the governance-plane files, the due-state JSON, the time-zone file, the store mode manifest and the `ReadScope` proof stay with Python. Python already loads them for each request, and it sends what it loads in the request frame, under the cap of D1. The child ports no file-reading code that the governance-plane change would delete.

### D17. The child never writes; Python applies its intents

**The invariant (I1).** The child opens nothing for writing. Every write, and every piece of request state that a later step reads, still happens once, with identical content. Python makes it.

**The intents.** The child's reply carries each one as data:
- the disclosure receipt at the boundary (`egress.emit_boundary_receipt`, in `commands.op_activate_context`), and the receipt for each refused unit (`egress.classify_units`);
- the vocabulary-delta due-state claim (`vocabulary_delta`, `due_state.claim`), on delivery and on an empty compare;
- the served-context row (`egress._record_served_activation`, `served_context.finalize`);
- the skills invocation pin (`skills_context._pin`, into `principal.invocation_served()`), which `skills_context.guard_block` reads at terminal egress;
- the selection heat for picked anchors (`working_set_heat.note_selection`) and the session's last served thread (`working_set_heat.note_session`);
- background build requests and warming notes (`working_set_runtime._schedule_build`, `build_record.note_warming`).

The call ledger entry (`query_log.log_activation_call`) stays in Python: `commands.op_activate_context` writes it in its outer `finally`, on every path.

**The order.**
1. Python installs the in-memory state that the backstop reads, such as the skills pin.
2. The backstop runs.
3. Python applies the remaining intents, filtered by what the backstop removed. No release receipt, served-context row, heat mark or session mark names an item that the backstop withheld. The backstop writes its own refusal receipts, as it does today.

**Every exit path (I1).** Python emits the boundary receipt in a `finally` block of `commands.op_activate_context`, so it receipts on every exit today. The Rust path keeps that block, and each exit fills it:
- **Served.** The reply's intents apply in the order above.
- **Served.** Python adds the child's receipt outcomes to the request's `DisclosureCollector`, after the backstop and filtered by it. The `finally` block emits the one boundary receipt, as today.
- **Deadline.** The interrupt reply is served as the served path is, with its partial packet and intents (D9).
- **Abstention.** A refusal, an empty turn or a readiness outcome replies with its intents, which may hold no outcome.
- **Fault.** When no reply arrives within the grace, or the child faults, Python runs the request on its own path, as D9 bounds it. Python decides and receipts it through the same `finally` block, and it counts as not served. The child wrote nothing, so no write happens twice.

**A late reply after a fault.** A reply can arrive after Python has fallen back. Only its refusal outcomes are used. Python keeps the request's `path_outcomes` and released set until the reply arrives or the child exits for any reason (D2), then drops them. A child that has exited sends no late reply.
1. The reader thread parks the reply in the request's slot. It never applies a reply while Python's path for the request runs.
2. The request's `finally` block marks the request done after its boundary receipt, and takes any parked reply. A reply that arrives after the mark goes to the intent applier directly.
3. Python drops each refusal whose `(request id, path, outcome)` its own path already recorded, read from the collector's `path_outcomes`.
4. Python drops each refusal for a path that its served packet released, so no request records both withheld and released for one path.
5. Python writes the rest as one receipt event of withheld outcomes only, with an event id derived from the boundary id. A late reply never records a release, and its partial packet and other intents are discarded.

**The read-scope proof.** `op_activate_context` runs inside `ownership.read_scope(vault_root, finalize=True)`, which re-runs the collection `ReadScope` proof at the request's end. Python keeps that scope on both engines, so the proof covers the Rust path as it covers Python's.

**The census is a test, not this list.** A Phase 1 test records every write that a Python activation makes, through the writers' own seams. It also records the request-scoped state that a later step reads, such as `principal.invocation_served()`. It compares both with the child's intents across multi-turn sessions, on the served, deadline, abstention, fault and late-reply paths. A write or state entry missing from this list fails that test.

## Follow-up change

These items leave this change. A follow-up change is written only after the gate of D14 passes, with the spike's evidence:
- a pure governance kernel crate, its PyO3 module and how it ships;
- a per-vault `governance_kernel` setting and routing Python's write-side calls to it;
- the scope-set owner-version change that a kernel switch needs;
- restricted callers and authorisation sessions;
- search (`ask_memory`) and the other read tools;
- the companion distribution and its release;
- the paired-change check between ported Python modules and their Rust counterparts;
- shadow on the live service, the diff log and rollout;
- the cut-over and the removal of the backstop;
- the memory goal (D11);
- moving writes to Rust.

## Risks / Trade-offs

- **The port is large.** Governance alone is a large Python package. → Phase 1 covers one caller and one operation, and the gate stops the programme before more.
- **Matching tests are not matching behaviour.** Tests can pass while real inputs differ. → The turn set compares whole packets and writes, and a fallback never counts as served.
- **A second reader on the store.** → Every child read is pinned and bounded (D2), and the drills of D13 test checkpoints, adoption and WAL growth.
- **The child's SQLite tokenises differently.** → The probe of D2 falls back visibly on any token difference.
- **A second process.** It adds memory, a supervisor and a failure mode. → The child starts only for `rust` vaults in the managed service, and the fallback is cold.

## Migration Plan

1. Finish Phase 0: the instrument and the baseline.
2. Build the Phase 1 child for owner activation, with every vault on `python`.
3. Pass the both-engine tests, the write census and the turn-set bar.
4. Run the gate on the instrument.
5. Undo: set the vault to `python`. The child drops the vault.

## Open Questions

1. **The Phase 0 instrument.** A copy of a real store, or a generated vault with matching proportions. The owner decides.
