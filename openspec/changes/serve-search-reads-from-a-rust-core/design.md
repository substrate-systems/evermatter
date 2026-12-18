## Context

This design is Phase 1 of moving Evermatter's read path to Rust. It is a spike. It answers one question: does a Rust read binary that serves owner `activate_context` end to end beat the best Python path, without changing who decides governance? Nothing in this change serves a request outside the gate harness. Later work is written after the gate answers, with the spike's evidence (see "Follow-up change").

**What the request costs today.** On real clients, the activation request thread spends most of its time on its own Python CPU. That CPU is spread over many stages: task context, lexical ranking, projection, the vocabulary delta, skills and carry. Inside those stages it goes to governance, SQLite reads, page parsing and registry loading. Stage CPU does not grow with the turn's length, so much of the work is the same for every turn.

**Background work in the same process inflates the request.** Under in-process background load, the request thread's CPU rises well above its quiet value. A measurement under load therefore mixes the request's own cost with contention from work that shares its process. The gate separates the two (D10).

**What a partial port gives.** This branch added the engine seam (`read_engine.py`) and an `oracle` engine that answers every index stage at no cost in the serving process. The contention drill ran `python` against `oracle`, and activation did not get faster. A Rust index core alone therefore cannot reach the bar. Only the whole path can.

**What the request path reads from the filesystem.** A static trace of the owner's `activate_context` path in store mode found:

| Read | Where | Store equivalent |
|---|---|---|
| Page bodies, registries, the find corpus, freshness, the vocabulary warm path | `vault.read_bounded_guarded_bytes`, `registry.load`, `find.FreshnessSnapshot` | Yes, already store-backed |
| Tombstones and policy in `_Governance` | `lifecycle.tombstone_snapshot`, `policy.load` | No. Stat and glob on every call |
| `_access.yaml` | `access.py`, `working_set.py` | No |
| The connector-boundary requirement file | `connector_boundary.py`, `vocabulary/instances.py` | No |
| Path resolution of each source reference | `context_task`, `vault_store/read.py` `_key_below` | Replaceable by lexical confinement over `owned_page` |
| State-directory files outside `vault_store` | the context catalogue and activation index sidecars, the Records collection store, `.governance.sqlite`, the due-state projection, the time-zone file, the store mode manifest, the collection `ReadScope` proof | SQLite files can be opened by the binary. The others have no store equivalent |

The due-state projection is not parsed on every request. `due_state._load_shared` parses it once per file token and shares the result, and the due-state queue can hold it in memory instead.

The trace did not cover `sensed_model`, upkeep, working-set heat, `bootstrap.added_entries`, capture method, the turn-slice lanes, the raw-protection scan, `freshness.recall_is_live` or the background fold.

**Earlier decisions that this design revises.**
- This change's earlier D2 kept the core away from every database file. D2 below replaces it.
- This change's earlier D5 kept every governance decision in Python. In Phase 1 the binary ports the read-side decisions, and Python's backstop still decides what is released (D5).
- An earlier draft of this change served live requests from a supervised child. Phase 1 now serves only inside the gate harness, and live serving moves to the follow-up change.

## Goals / Non-Goals

**Goals**
- A Rust read binary serves owner `activate_context` from turn in to packet out, reading a store copy read-only, inside the gate harness.
- Exact parity with Python on governance, release and writes, proven on both engines and on a synthetic turn set.
- A measured gate that decides whether the follow-up change is written.
- An early stop: the Python half is measured against a replay child before the port starts.

**Non-Goals**
- **Serving outside the harness.** No release ships the binary, and no setting selects it.
- **Who decides governance.** The stored scope rows stay as Python's kernel writes them today. Python's backstop decides every released packet.
- **Writes.** Ingestion and every write stay in Python.
- **Models.** The encoder, reranking, OCR, ASR and media stay in Python.
- **Every item in "Follow-up change".**

## Invariants

Each invariant applies on every path in this change's scope, not only on the path where it was found.

- **I1. The binary never writes.** Every write and every piece of request state that a Python activation leaves today still happens, once, with identical content. On a served or abstaining request, Python makes them from the binary's intents, after the backstop. On every other path, Python's own path makes them, and Python discards the binary's reply whole (D13).
- **I2. Who decides governance does not change.** The binary reads Python's stored scope rows as they are. It ports the read-side decisions exactly. Python's final release check runs on every packet that the binary serves. It renders every held block from the units that the binary selected, and guards each by today's rule for that block (D5).
- **I3. Every binary read is pinned and bounded.** The Python thread that waits for a read holds the pin of a Python read of the same kind. It releases the pin only after the reply, or after the binary has exited (D2).
- **I4. One input identity.** The binary and the backstop read every input at the generation that Python's request names, or the request reports `revision_skew` and names the input. Vector lanes follow Python's catch-up rule instead (D6, D11).
- **I5. The gate measures the request's own work.** Both engines run warm, on one build, under the same load, with Rust serving at least the lanes that Python serves. A loaded arm compares only against decontended Python (D10).
- **I6. One tokeniser behaviour per process pair.** The binary's tokeniser behaviour equals the serving process's (D2, D4).
- **I7. A release difference is a release diff.** Any difference, inside a stated tolerance or not, that changes which items are released counts as a release diff (D4, D11).

## Decisions

### D1. The harness, the replay child and the read binary

**The gate harness** owns every run in this change. It starts the managed serving process on a store copy, with the test override `EVERMATTER_READ_ENGINE` and a harness variable that names the child's command. Without both, no child starts. The per-vault `read_engine` setting does not accept `rust` in Phase 1.

**The Python half.** Under the override, owner activation sends its request to the child and serves the reply through Python's backstop (D5) and intent applier (D13). Every other operation and caller reads on Python. The Python half starts the child at the first request, and again at the next request after an exit. It runs no supervisor.

**Two children speak one protocol.**
1. **The replay child** returns recorded packets and intents from a Python run of the same turns. It reads no store. It lets the harness measure Python's remainder before any port exists (D10).
2. **The read binary** is the port of owner activation. It reads the store copy and computes each reply. The harness drives it in parity runs (D11) and in gate runs (D10).

**Transport.** Messages travel over the child's inherited standard input and output. Each frame is:
- a big-endian `u32` header length;
- a JSON header `{id, op, vault, …, blocks[]}` of at most 64 KiB;
- the binary blocks that the header lists.

A block is one of these kinds:
- `u32`, `f32` or `f64` little-endian arrays;
- `bytes`, an opaque byte string;
- `strs`, a list of byte strings with `u32` lengths.

Paths, turns and texts cross only in byte blocks, never in the header. Paths are encoded as UTF-8 with `surrogatepass`. The child treats them as opaque bytes. Byte order equals code point order, which is today's tie-break order.

**Frame size and staging.** A frame stays at or under 4 MiB. A larger message is staged: `begin`, any number of `part` frames, then one `commit`. Each `begin` carries a stage id that Python allocates, so stages from different request threads interleave safely on one pipe. The child discards an uncommitted stage 60 seconds after its last frame. It replies `stage_unknown` to a `part` or `commit` that names no open stage.

Only the parent holds the pipes, so they need no name and no ACL. End of file tells the child that its parent has gone.

**Schema.** One schema file, `native/read-core/protocol.json`, defines every operation, header field and block. The Rust and Python bindings each load or generate from it, and a test fails when either binding drifts.

**Python side.** One writer lock serialises frames, so a request waits behind at most one frame. One blocking reader thread matches replies to futures by `id`. The reader thread fails the open futures only after the child process has exited.

**What crosses per request.**
- **In:** the turn, the caller's binding and purpose, the encoder's query vectors, the input generations of D11, the interrupt point of D9, and the digests of the state that has no store equivalent (D12).
- **Out:** the packet, the write intents of D13, and the binary's per-stage spans with its thread CPU for the request.

Everything else the binary reads from the store (D2).

Alternatives considered:
- **A Unix socket or a named pipe.** Rejected: a rendezvous name needs an ACL and cleanup, and the parent already holds the child's pipes.
- **gRPC or Cap'n Proto.** Rejected: a code generator and a second runtime for one local client.
- **The read path as a PyO3 module.** Rejected: it would load a second SQLite library into the serving process (`move-store-hot-paths-to-rust` D1).
- **Timing the binary alone from recorded frames.** Rejected: it would leave out framing, the backstop, intents and contention in the serving process.

### D2. The binary reads the store directly, read-only

The binary opens the store and every SQLite sidecar that owner activation reads: the lexical sidecar, the vector sidecars, the context catalogue and activation index sidecars, and the Records store. It never writes (I1, D13).

**Why not stream rows from Python.** A cold activation reads catalogue rows, resolver entries, lexical candidates and page bodies. CPython's `sqlite3` releases and takes back the GIL on every step, and builds a Python object for every row (`runtime_resources.py`). Streaming would keep exactly the per-row cost that this change removes.

**How the binary opens a file.**
- `mode=ro` and `PRAGMA query_only`, from a small pool of connections per file.
- One short read transaction per file for each request, opened after the request's commit frame and closed before the reply. A transaction never spans requests.

**Pins and bounds (I3).** The Python thread that waits for a binary read holds the pin that a Python read of the same kind takes.
- **Snapshot reads.** A Python snapshot read takes `connection.pinned_read` (`vault_store/read.py`, `snapshot`), not a reader-gate slot. The store thread's WAL bound names the oldest pin. So the waiting request thread holds `pinned_read` for the binary's read, under a fixed holder label.
- **Records reads.** A Python Records read takes a reader-gate slot (`take_store_read`, or `take_reserve` for a short internal reader). So the request thread takes the same slot for the binary's Records read.
- **Loads.** Python's loader thread sends each load and catch-up (D6) as its own operation, and holds `pinned_read` for the file while it waits. It sends `interrupt` at `read_core.load_budget_seconds` (default 120).
- **The bound.** A request read ends at its interrupt point (D9). The binary calls `sqlite3_interrupt` on its connections and sends its interrupt reply.
- **A missing reply ends in an exit.** When no reply arrives within `read_core.reply_grace_ms` (default 500) after the interrupt point or the `interrupt` frame, the waiting thread kills the binary. It releases its pin and slot only after the process has exited. So no binary read runs without its pin.

**Threads.** The binary runs requests on a bounded pool and loads on one loader thread. Its frame reader acts on `interrupt` frames itself and never runs a read.

**Answers to the earlier D2's reasons.**
1. **Checkpoints.** An open reader blocks the `TRUNCATE` checkpoint under `busy_timeout=0` (`collection_store/connection.py`). The pin makes every binary read visible to the store thread's WAL bound, as a Python snapshot read is. A binary Records read waits at a closed reader gate as a Python one does.
2. **Replaced files.** The lexical sidecar detects replacement by `(st_dev, st_ino)` and publishes under a cross-process lock (`lexstore.py`). The binary reopens a file whose identity has changed. Phase 1 runs on Linux, where a replace succeeds while handles are open. A takeover adoption requires that no reader holds the store open (`collection_store/admission.py`). So the harness runs no adoption while the binary is connected.
3. **Guards.** `store_guard.py` is not a security boundary. Leases, claims and mutation locks are write authority, so a reader needs none of them. The binary ports the read readiness checks: `derived_behind`, `rows_behind` and `require_current_parser` (`vault_store/read.py`). It takes `reserved_paths` as data, never as a second copy in Rust.
4. **SQLite parity.** Two processes on one WAL is normal SQLite use. The hazard that `move-store-hot-paths-to-rust` D1 names is two SQLite libraries in one process. D4 states what the binary must match.

**Handshake.** Within 5 seconds of start, the child reports its schema hash, its build, `sqlite_version()` and its compile options.
- **The tokeniser probe (I6).** The probe text holds every assigned code point of the serving process's Unicode tables, in runs. The binary and the serving process each run it through every FTS5 tokeniser that the store uses (`unicode61`, `trigram`, `ascii`), and through `bm25.tokenize` or its port. Each side reports a digest of the tokens.
- A schema or build mismatch, a token digest mismatch or a missing feature makes the harness run invalid. The harness names the reason: `version_mismatch` or `tokenizer_mismatch`.
- **What the probe does not claim.** The probe compares the binary with the serving process. An index that an older SQLite built can already differ from the serving process's tokeniser today. That exposure exists on Python too, and this change does not close it.

Alternatives considered:
- **Python streams the rows.** Rejected above.
- **A long-lived read transaction.** Rejected: it would hold the WAL open across checkpoints.
- **A reader-gate slot for every binary read.** Rejected: snapshot reads take no slot in Python, and the slots are sized for Records reads.
- **Releasing the pin at the fallback and handing it to another thread.** Rejected: the kill-then-exit rule keeps I3 with no pin held for a request that has ended.

### D3. Lexical statistics are content-addressed inside the binary

The binary moves today's admitted-statistics algorithm into Rust and reads its inputs itself, within the request's transactions.

- **The term store.** For each `(path, identity)` pair, the page's token count and its term counts. The identity alone is not enough: the stemmed text also reads the page path, so two pages with the same bytes, or a renamed page, have different texts under one identity. The binary splits the stemmed text exactly as Python's `str.split()` does.
- **Statistics entries.** Each holds an admitted corpus: its pages with their identities and row attributes, the postings, the page lengths and the Okapi figures. An entry is keyed by today's fingerprint over the admitted rows' path-and-identity frames, and by a digest of the row attributes that the identity does not cover (`rowid`, `in_kb`, `in_vault`, `carried`, the navigation flag and the status label).
- **Bounds.** At most 4 statistics entries per vault, as `_ADMITTED_STATISTICS_MAX`. One term store per binary holds every vault's terms, up to `read_core.term_store_max_bytes` (default 256 MiB). It evicts the least recently used identity that no held entry references.

The `(path, identity)` pair changes with the text, and the keys cover every other input. So a cached entry can only serve the snapshot that it matches.

### D4. Exact read parity

The binary ports exactly what Python does. Where a Python result depends on a library, the binary reproduces that library's result.

- **The tokeniser (I6).** The binary ports `bm25.tokenize`, including its Snowball stemmers. The handshake probe of D2 compares the port with Python's at every start.
- **Okapi.** The scorer reproduces `rank_bm25` 0.2.2 in `f64` with the same order of operations. The idf floor averages over the admitted vocabulary in first-seen order. The token list keeps its order and its duplicates.
- **FTS5.** The binary's SQLite must tokenise as the serving process's does with the store's tokenisers: `unicode61 remove_diacritics 0` with the categories `L* N* Co M*` (`lexstore._FTS_TOKENIZE`), `trigram` with `case_sensitive 1`, and `ascii` with `detail=none`. It also needs `bm25()` and `json_each`.
- **Records expression functions.** The Records store has expression indexes on two Python functions: `exomem_native_operand_v1` (`collection_store/native_operands.py`) and `exomem_title_fold_v1` (`collection_store/title_fold.py`). The binary registers bit-exact Rust ports under the same names. Title folding depends on the Unicode version of `unicodedata`. When the version recorded for the store differs, the harness run is invalid with the reason `unicode_version`.
- **Vectors.** numpy's BLAS and Rust sum products in different orders, so vector scores can differ in their last bits.
  - Scores agree within `1e-5` absolute on unit-normalised vectors.
  - Order agrees except among results whose scores lie within `1e-5` of each other.
  - A threshold cut can flip only for a score within `1e-5` of the threshold.
  - A difference inside the tolerance that changes which items are released counts as a release diff (I7).
- **Registries as data.** Registry behaviours, roles and learned cues come from the store's registry rows, never from constants in Rust.

Lexical, governance and release results stay exact.

### D5. Governance: the binary ports the read-side decisions, Python's backstop decides

**Who decides (I2).** This change does not move governance authority.
- The binary reads the stored scope rows (`page_scope_set`) as Python's kernel writes them today.
- The binary ports the read-side decisions that owner activation makes: admission, membership over the stored facts, scope-set levels, purpose narrowing and the release walk. Each port reproduces Python's result exactly, and parity proves it (D11).
- The binary takes the policy, tombstones and other plane state through the digests of D12. It compiles the policy from those bytes as Python does.

**The backstop.** Python's final release check (the terminal release filter in `governance/egress.py`) runs on every packet that the binary serves.
- It reads at the binary's input generations (D11).
- What the backstop releases is what the caller gets.
- Any item that the backstop removes counts as a governance diff.

**Every held block comes from Python's decision.** Terminal egress (`egress.py`) restores seven blocks from the invocation's pins:
- the map (`context_views.pinned_map_block`);
- the turn slice (`context_views.pinned_slice_block`);
- task context (`context_task.guarded`, which rechecks each source version);
- skills, stance, domain profiles and positions (each module's `guard_block`).

One rule covers all seven.
1. Python installs each pin from the binary's intent (D13). A pin carries the units that the binary selected: the map and slice items, the task-context sources and order, or the block's served units. It never carries a block that Python serves as is.
2. Python renders each block from those units, with its own projection and rendering code. That work counts in `R` (D10).
3. Each block's guard then decides the units as today. Any withheld unit, or for task context any failed source recheck, empties a unit block or task context whole as `unavailable`. The map and the turn slice drop withheld items, as `_guard_view_items` does today.
4. Nothing that the binary rendered reaches the caller. Parity compares the binary's rendering with Python's, and a difference counts as a release diff.

Terminal egress also reads request state that Python itself writes there, such as the profile-fit release (`_PROFILE_FIT_SOURCE`). The binary sends no intent for it.

**Lazy lookups become data.** `membership.evaluate_subject` and `page_admission.subject_scopes` take the vault root and look up state lazily (`state_paths.pinned_lookups`, `governance/admitted_view.py`). The binary cannot call back into Python, so it receives those facts as data or reads them from the store.

**Safety.** `panic = "unwind"` with the panic caught at the frame boundary, no `unsafe`, and fuzzing of policy compilation.

### D6. Vector, unit and CLIP reads

The binary reads the vector, unit and CLIP sidecars itself (D2) and holds their matrices.

**Loads and catch-up (I3).** Python's loader thread asks for every load, and the binary runs no sweep:
- **A full load** at start-up, and when a sidecar has moved beyond the catch-up bounds.
- **A catch-up** when a reply reports a lane behind within the bounds. The binary ports today's bounded catch-up (`embedding_index`): it reads only the changed paths, within `CATCHUP_MAX_PATHS`, `CATCHUP_MAX_GENERATIONS` and `CATCHUP_MAX_ROUNDS`.

No request waits for a load. A load that fails or misses its budget retries after `MATRIX_LOAD_RETRY_SECONDS`, doubling to at most 64 times that, as Python does. Until a retry succeeds, the lane reports `load_failed`.

**The vector catch-up rule replaces an exact token (I4).** For each vector query, the binary reads the sidecar token in its own transaction and applies Python's rule:
1. When the matrix holds that token, the binary queries it.
2. When the change log names every changed path within the catch-up bounds, the binary serves a masked view, as `_serve_lagging` does: changed paths' rows are masked, and the lane reports `lagging`.
3. Otherwise the lane reports `cold`, and the reply asks for a full load.

A vector token difference is therefore never a `revision_skew`.

**Units are served only at the exact token.** Unit coverage and the unproved set must match the read token, as on Python.

**A degraded lane is a diff.** A `cold`, `lagging` or `load_failed` lane counts as not served unless Python reports the same state for the same request. Parity records a difference as a diff kind named for its reason: `lane_cold`, `lagging` or `load_failed`.

### D7. Memory is reported, not gated

The serving process keeps its own index copies, because every other operation still reads them on Python. So both processes hold index copies, and total memory would compare an unfinished state. The gate reports resident memory of the serving process and the binary, by owner where it can. The memory goal is gated in the follow-up change.

### D8. Build and CI

- **Rust builds only for crate changes.** CI builds the crate, with a cached cargo build, only when a pull request changes files under `native/`. That run also runs `cargo test`, `cargo clippy` and the both-engine tests of D11.
- **No load on the shared tiers.** Pushes to `main` and the Full tier do not run them. A Python change can therefore break parity unseen, so every gate run first rebuilds the binary and reruns parity (D10).
- **No release ships the binary.** It is built from the crate under `native/read-core/` for the harness only.
- **No wall-clock benchmark.** A CI check that needs a performance signal counts operations, such as statements stepped and rows read, never time.

### D9. A deadline or a missing reply is not served

**The interrupt point** is the call's request budget minus `ACTIVATION_STAGE_RESERVE_SECONDS` minus `read_core.reply_grace_ms`. Python sends it in the request frame.

**The steps.**
1. At the interrupt point, the binary stops its reads and sends an interrupt reply. The reply carries no packet and no intents.
2. Python then serves the request on its own path with the budget that remains, under `context_task._serve_until_the_call_deadline` as today. So no response outlasts the call's deadline by more than one stage reserve, the bound that Python has today.
3. When no reply arrives within the grace, Python kills the binary and waits for its exit (D2). It then serves the request on its own path in the same way.
4. The request counts as not served, with the reason `deadline` or `no_reply`. The harness's run file records the reason.

Python has little budget left in these cases, so its packet is close to empty. Only the harness sees it. A partial packet from the binary moves to the follow-up change.

**Degradation.** Inside a request, a lane that misses its own lane budget degrades as a budget skip does on Python, with today's statuses and a reason: `cold`, `lagging` or `load_failed`.

### D10. The order of work and the gate

**Step 1: the instrument.** The harness runs the managed service on a copy of a real store, kept in the owner's private state. The service runs its real background threads. A writer process and a second client add load.
- **Load levels.** Each level is defined by its workload: the number of concurrent clients, the writer's rate and the background jobs enabled. The levels are quiet, a writer at the live write rate, and two levels of background jobs chosen from the live service's observed curve. Each level's measured background CPU is its calibration, not its definition. The harness config holds the workloads, and the private evidence holds their source.
- **Calibration.** `c` is the copy's quiet request-thread CPU per activation ÷ the live median for quiet calls. The harness recomputes `c` on each run. The instrument is valid when `c` lies between 0.5 and 2.
- **The scaled budget** is 1 s × the smaller of `c` and 1. A copy that runs lighter than live tightens the bar, and calibration never loosens it.
- **Repeats.** Every arm runs warm, after every index has loaded. The repeats are paired and alternate their order.

**Step 2: the Python half against the replay child.** The harness builds the Python half of D1, D2, D5, D12 and D13 first, and runs it against the replay child. It measures `R`, Python's remainder, quiet and at the live write rate, as p50 and p95:
- the wall time and request-thread CPU per activation for framing, state digests, the encoder, rendering the seven held blocks (D5), the backstop, applying intents and the MCP surface;
- the span that holds `R`'s tail. The tail is expected in the backstop's reads (the `egress.cross_check` span, `_withheld_cross_check`), not in the writes of intents.

**The stop rule.** This change pre-registers a maximum intrinsic speed-up of 4. The required speed-up is (Python's quiet wall p50 − `R`'s quiet p50) ÷ (the scaled budget − `R`'s quiet p50). When it exceeds 4, or `R`'s quiet p50 reaches the scaled budget, the programme stops before the port, and the owner decides.

**Step 3: the port.** The read binary ports owner activation (D2 to D6), and the harness drives it as D11 says.

**Decontended Python.** Under load, Python's request CPU rises with background work in its process. A loaded ratio would therefore credit the port for decontention. So a loaded arm compares only against decontended Python: the Python path with that background work moved out of the serving process.
- **The check.** At each loaded level, take Python's median request-thread CPU per call ÷ its quiet median. Divide that by the encoder's CPU inflation at the same level, which measures contention that both engines share. Python is decontended at that level when the result is at most 1.25.
- **Not judged.** A loaded arm whose run reports no decontended Python at its level is "not judged". It neither passes nor fails the gate. When no loaded arm is judged, the quiet arm answers the gate alone.
- Both engines run on one build in every arm.

**The figures.**
- **Wall time.** Activation p50 and p95 on each engine, at each load level.
- **Intrinsic `k`**, on the quiet arm only: Python's request-thread CPU per activation ÷ (the binary's request CPU + `R`'s request-thread CPU). The binary's request CPU sums the thread CPU of every binary thread that worked on the request, loads excluded. `k` is reported, not gated.
- **Load CPU.** The binary's CPU on loads and catch-ups, reported on its own.
- **Process CPU.** The serving process's CPU plus the binary's CPU over the run, divided by the activations served, on each engine.
- **Served share.** For each lane, the share of requests that it served. A lane that reports `lagging`, `cold` or `load_failed` counts as not served, in both arms. So does a request that ended as `deadline` or `no_reply`. Requests that ended as `revision_skew` are excluded from both arms.
- **Skew.** The `revision_skew` rate.
- **Memory.** Resident memory of each process, reported only (D7).
- **Calibration.** `c` and the scaled budget of the run.

**The bar.** The follow-up change is written only when:
- on the quiet arm, the Rust path's wall p50 is at most the scaled budget;
- at each judged load level, the Rust path's p95 is at most 0.7 times decontended Python's p95;
- at each judged load level, process CPU per activation on Rust is at or below decontended Python's;
- each lane's served share on Rust is at least Python's, at every level;
- the skew rate is at most 1%;
- the gate's packets pass the turn-set bar of D11.

A fresh evaluator re-derives every figure from the run files. When the gate misses, the programme stops, and the owner decides. No figure from the instrument enters the repository.

### D11. Proof

**Both engines on the command-driving tests.**
1. List the existing tests that drive owner activation through a command and can reach the engine. Tests that import governance modules directly are not on the list.
2. Run the list on `python` and, under the harness override, on `rust`.
3. Each Rust run asserts, from the client's counts, that the binary served every activation. A request that ended as `deadline`, `no_reply` or `revision_skew` counts as not served, so a test cannot pass on Python alone.
4. Each run compares packets, receipts, due-state claims and the other writes of D13 across multi-turn sessions (I1). The list includes the refusal and empty-turn tests.
5. The deadline tests run on both engines and do not compare packets. On Rust each asserts the reason `deadline` and that Python's own path wrote the receipts once.

**Parity scope.** The owner caller, with every governance input that its path reads: tombstones, the Records that owner activation reads (`activation.subject_records_reserve`) and the caller's purpose.

**One input identity (I4).** The request frame names the generation of every input that the binary reads, except the vector sidecars (D6):
- the canonical store revision (`snapshot_identity`, `vault_store/read.py`);
- the lexical catalogue's generation;
- the context catalogue and activation index generations;
- the Records store revision;
- the plane identities: the tombstone snapshot's marker revision and fingerprint, the policy fingerprint (`Policy.fingerprint`), the `_access.yaml` fingerprint (`access.policy_fingerprint`) and the connector-boundary digest (`connector_boundary.snapshot`).

The binary checks the store generations when it opens its transactions. The plane state reaches it by digest (D12), so it reads exactly what Python sent.

**The backstop reads the same plane state.** Python runs the backstop inside the tombstone pin (`_PINNED_TOMBSTONES`, `governance/lifecycle.py`), set to the snapshot that it sent. It runs under the policy object whose fingerprint the frame names. Before the backstop, Python rechecks every plane identity against the vault.

1. On any mismatch, Python refreshes its snapshot and sends the request once more, when the time left before the interrupt point allows it. Otherwise the request goes to step 2 at once.
2. A second mismatch, or no time to retry, runs the request on Python's own path with the reason `revision_skew`. The reason names the input that differed. Python discards the binary's reply whole.

`revision_skew` is its own diff kind and is not a governance diff. Every parity run and gate run reports its skew rate. A run is invalid when the rate exceeds `read_core.revision_skew_max_share` (default 1%).

**The turn set.**
- The turns are synthetic. They are written from the store copy's own titles and topics, plus hostile turns: an unexpected request, a question about the system, a refusal, an empty turn and mixed scripts. No real turn is logged. A run file holds a turn only as a length and a sha256.
- Both engines run every turn on two identical store copies, in multi-turn sessions, so that continuity, due-state claims and session marks carry from turn to turn.
- Parity runs quiesce the background threads on both store copies, so that no background write separates the copies between turns.
- Each diff becomes a fingerprint: the stage, the first diverging position and the length delta. Fingerprints are grouped by kind. Writes are compared as events in the same way.
- The bar is no governance diff and no release diff. A vector diff inside D4's tolerance is its own kind, unless it changes which items are released (I7).

**A fix must prove itself.** A fix for a diff kind passes only with:
- a test that fails on the old code;
- a blind review that the fix ports Python's behaviour.

A matching output alone does not pass.

**Store-access drills, on Linux.**
- A `TRUNCATE` checkpoint while the binary reads.
- A lexical sidecar replacement by a publisher in the serving process and by one in another process.
- Binary reads, loads and catch-ups during ingestion, to measure WAL growth and the share of lanes served `lagging`.
- A binary killed mid-request and a binary that never replies. Each asserts the reason, that the pin was released only after the exit, and that Python's own path wrote the receipts once.

**The `oracle` engine** stays for drills and tests.

### D12. State with no store equivalent crosses by digest

`_Governance`, `_access.yaml` and the connector-boundary requirement stay files, as `make-vault-store-canonical` D1 keeps them. A separate change moves them into store rows. Until then, the plane files, the due-state projection, the time-zone file, the store mode manifest and the `ReadScope` proof stay with Python. The binary ports no file-reading code that the governance-plane change would delete.

**Python sends digests, not bytes.** Python already holds each item in memory, under an identity: a file token, a queue revision or a fingerprint. It computes each item's sha256 once per identity, never per request. The request frame carries only the digests.

**The binary keeps a cache keyed by digest.**
1. The cache holds item bytes up to `read_core.state_cache_max_bytes` (default 256 MiB). It evicts the least recently used digest that no open request names.
2. When a request names a digest that the cache lacks, the binary replies `state_missing` with the digests.
3. Python then sends each missing item once with `put_state`, staged across frames, and sends the request once more.
4. A second `state_missing` counts the request as not served, and Python serves it on its own path.

A changed item has a new digest, so the binary never serves an old item under a new identity. The cost of sending a changed item counts in `R` at the live write rate (D10).

### D13. The binary never writes; Python applies its intents

**The invariant (I1).** The binary opens nothing for writing. Every write, and every piece of request state that a later step reads, still happens once, with identical content. Python makes it.

**The intents.** The binary's reply carries each one as data:
- the disclosure receipt at the boundary (`egress.emit_boundary_receipt`, in `commands.op_activate_context`), and the receipt for each refused unit (`egress.classify_units`);
- the vocabulary-delta due-state claim (`vocabulary_delta`, `due_state.claim`), on delivery and on an empty compare;
- the served-context row (`egress._record_served_activation`, `served_context.finalize`);
- the selected units of the seven held blocks, from which Python renders and pins each block into `principal.invocation_served()`:
  - the map and turn-slice items, pinned through `context_views` for `pinned_map_block` and `pinned_slice_block`;
  - the task-context sources and order, pinned as `context_task._remember_sources` does for `context_task.guarded`, with the projection cost that the guard reads;
  - the served units of skills, stance, domain profiles and positions, pinned by each module's `_pin`;
- the graph-quote access decision that `working_set.graph_quote_access` memoises for the invocation;
- the selection heat for picked anchors (`working_set_heat.note_selection`) and the session's last served thread (`working_set_heat.note_session`);
- background build requests and warming notes (`working_set_runtime._schedule_build`, `build_record.note_warming`).

The call ledger entry (`query_log.log_activation_call`) stays in Python: `commands.op_activate_context` writes it in its outer `finally`, on every path.

**The order.**
1. Python renders the seven held blocks and installs their pins and the other state that the backstop reads (D5).
2. The backstop runs and guards each held block by its own rule.
3. Python applies the remaining intents, filtered by what the backstop removed. No release receipt, served-context row, heat mark or session mark names an item that the backstop withheld. The backstop writes its own refusal receipts, as it does today.

**Every exit path (I1).** Python emits the boundary receipt in a `finally` block of `commands.op_activate_context`, so it receipts on every exit today. The Rust path keeps that block.
- **Served.** Python adds the binary's receipt outcomes to the request's `DisclosureCollector`, after the backstop and filtered by it. The other intents apply in the order above. The `finally` block emits the one boundary receipt.
- **Abstention.** A refusal, an empty turn or a readiness outcome replies with its intents, which may hold no outcome. They apply in the same order.
- **Not served.** On `deadline`, `no_reply`, `revision_skew`, a second `state_missing` or an exit, Python serves the request on its own path. Python's path makes every write, and the `finally` block receipts it.

**Replies after a fallback are discarded.** Once Python takes the request onto its own path, it discards every reply for it, whenever the reply arrives. Python keeps no outcome, set or key for a late reply. The binary wrote nothing, so Python's path is the complete record, and no write happens twice.

**The read-scope proof.** `op_activate_context` runs inside `ownership.read_scope(vault_root, finalize=True)`, which re-runs the collection `ReadScope` proof at the request's end. Python keeps that scope on both engines, so the proof covers the Rust path as it covers Python's.

**The census is a test, not this list.** A Phase 1 test records every write that a Python activation makes, through the writers' own seams. It also records the request-scoped state that a later step reads, such as `principal.invocation_served()`. It compares both with the binary's intents across multi-turn sessions, on the served, abstention and not-served paths. A write or state entry missing from this list fails that test.

## Follow-up change

These items leave this change. A follow-up change is written only after the gate of D10 passes, with the spike's evidence:
- serving outside the harness: a child that the managed service starts and supervises, with pings, faults, restarts and a cold fallback;
- request and load queues with a progress floor inside the child;
- a partial packet at the deadline, and a port of `context_task._guard_reserve` with its inputs, the `full_source_access` bit included;
- the per-vault `read_engine` setting for `rust`, and the visible fallback reasons in diagnostics, the call ledger and status (`caches.read_core`);
- the binary's path and sha256 check, its release and the companion distribution;
- a nightly parity workflow;
- `release_store` before an adoption or a replacement, pins that the parent holds for the child, and Windows drills;
- a pure governance kernel crate, its PyO3 module and how it ships;
- a per-vault `governance_kernel` setting and routing Python's write-side calls to it;
- the scope-set owner-version change that a kernel switch needs;
- restricted callers and authorisation sessions;
- search (`ask_memory`) and the other read tools;
- the paired-change check between ported Python modules and their Rust counterparts;
- shadow on the live service, the diff log and rollout;
- the cut-over and the removal of the backstop;
- the memory goal (D7);
- moving writes to Rust.

## Risks / Trade-offs

- **The port is large.** Governance alone is a large Python package. → Phase 1 covers one caller and one operation. The stop rule of D10 measures the Python half before the port starts.
- **Matching tests are not matching behaviour.** Tests can pass while real inputs differ. → The turn set compares whole packets and writes, and a fallback never counts as served.
- **A second reader on the store.** → Every binary read is pinned and bounded (D2), and the drills of D11 test checkpoints, replacement and WAL growth.
- **The binary's SQLite tokenises differently.** → The probe of D2 invalidates the run on any token difference.
- **Large state that changes often.** A due-state projection that changes on many turns is sent again each time. Only a writer changes it, so the quiet stop rule does not see the resends. → `R` at the live write rate shows their cost, and the gate's loaded arms judge it.
- **Decontended Python may not ship.** → A loaded arm with no decontended Python is not judged, and the quiet arm answers the gate alone (D10). An unjudged arm judges nothing: such a pass says nothing about Rust under load.
- **A quiet-only pass leaves the writer's cost unjudged.** → The gate reports `R` at the live write rate beside the quiet pass, so the owner sees it.

## Migration Plan

1. Build the instrument and calibrate it (D10, step 1).
2. Build the Python half, run it against the replay child, and apply the stop rule (D10, step 2).
3. Port owner activation as the read binary (D10, step 3).
4. Pass the both-engine tests, the write census and the turn-set bar (D11).
5. Run the gate on the instrument (D10).
6. Undo: unset the harness override. No live request ever reached the binary.
