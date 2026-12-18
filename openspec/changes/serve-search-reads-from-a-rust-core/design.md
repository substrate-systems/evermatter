## Context

The serving process runs request threads, the collection store thread and background passes in one CPython interpreter. Under load, a request stage spends most of its wall time waiting for the GIL and for a core, not on its own CPU. Spike 1 (`move-store-hot-paths-to-rust` D2, Result) found the lexical stage's time in admission and in the FTS5 candidate match. Those are outside what an in-process native call replaces. `move-store-hot-paths-to-rust` D1 allows Rust that touches the store only as a separate process.

The serving process holds three resident search indexes for each vault:

- **Vector.** `EmbeddingIndex` (`embeddings._INDEX_CACHE`) holds the chunk matrix `_EmbCache` and the semantic-unit matrix `_UnitCache`.
  - The `.embeddings` sidecar keys both by its token `(epoch, generation, instance)`, the recall-policy identity and the space identity.
  - In-process writes patch the chunk matrix copy-on-write (`_patch_cache`). A bounded catch-up follows writes made elsewhere (`_catch_up_cache`, `CATCHUP_MAX_*`).
  - Under the `service-v1` resource policy, chunks are scored from disk.
- **Lexical.** `LexicalStore` reads an FTS5 catalogue. Its `fts.stemmed` column holds the space-joined output of `bm25.tokenize`.
  - The admitted branch builds `CorpusPostings` and Okapi statistics per admitted set on the request thread (`_admitted_corpus_statistics`).
  - Each page row carries an identity: a 17-byte keyed digest that changes whenever the page's stemmed text changes (`_page_identity`).
  - Statistics are keyed by a fingerprint over the admitted rows' path-and-identity frames. They are rebuilt from a base that holds the term counts of each known identity.
- **CLIP.** `ClipIndex._ClipCache`, loaded lazily on the calling thread.

Callers of the three indexes:
- find's vector, admitted-lexical and CLIP lanes;
- activation's carry, units, material, dense-reading and related-page lanes, and the owner's task candidates (`working_set`, `working_set_runtime`);
- `domain_profile_selection`, `topic_brief`, `passage_evidence` and `corpus_aware`;
- the derived drain, through `deferred_write_advisory`;
- warm-up;
- the CLIP-orphan and audit sweeps.

Claims, `semantic_drain`, `capture_inventory`, `ownership_rotation`, the media worker, backfill and face scan read SQL or only write. Their writes reach the resident caches through the patch paths.

## Goals / Non-Goals

**Goals**
- One resident copy of each search index per vault, held in a separate process. The process serves reads on many threads, outside the GIL of the managed serving process.
- Exactly today's lexical results for every caller, and today's vector results within a stated floating-point tolerance (D6). A stage that cannot be served degrades visibly, as a budget skip does, and is counted.
- Governance stays in Python: admission, receipts, the registries and every decision about a returned candidate.
- A per-vault switch, a cold fallback and no data conversion.
- An early bound on the possible gain, and a contention drill that shows the real gain before any real vault switches.

**Non-Goals**
- **Sub-second activation by itself.** This change removes the index stages' compute, and their GIL and core waits, from the serving process. Admission's per-request work and the remaining Python CPU are separate levers. The drill reports how much remains.
- **Moving other work out of Python.** The store, derivation, admission and query embedding stay in Python.
- **The lexical paths that stay on SQLite** (D4): the catalogue ranking (`bm25()` over FTS5), title contact, trigram search, name mentions and unit-level lexical ranking.
- **One-shot commands** (D10).
- **Switching Cloud cells on.** That is a later decision.

## Decisions

### D1. One supervised child, framed messages over inherited pipes

The managed serving process starts one read-core child, lazily, when the first vault resolves to `rust` (D10). The child holds an index for each such vault. It runs at normal priority, because it serves the request path. It starts with an allowlisted environment, as `sensor_worker` does, and takes its CPU thread count from `runtime_resources.resolve_policy()`.

**Transport.** Messages travel over the child's inherited standard input and output, on every platform. Each frame is:
- a big-endian `u32` header length;
- a JSON header `{id, op, vault, class, …, blocks[]}` of at most 64 KiB;
- the binary blocks that the header lists.

A block is one of these kinds:
- `u32`, `f32` or `f64` little-endian arrays;
- `bytes`, an opaque byte string;
- `strs`, a list of byte strings with `u32` lengths.

Paths and stemmed text cross only in byte blocks, never in the header. Paths are encoded as UTF-8 with `surrogatepass`. The core treats them as opaque bytes. Byte order equals code point order, which is today's tie-break order.

**Frame size and staging.** A frame stays at or under 4 MiB. Any change larger than one frame is staged: `begin`, any number of `part` frames, then one `commit` that applies the whole change atomically. Each `begin` carries a stage id that Python allocates, and every `part` and the `commit` name it. Stages from different feeders and request threads therefore interleave safely on one pipe. The core discards an uncommitted stage 60 seconds after its last frame, so a long load that keeps sending never ages out, and replies `stage_unknown` to a `part` or `commit` that names no open stage. That is an ordinary reply, not a fault.

Only the parent holds the pipes, so they need no name and no ACL. End of file tells the child that its parent has gone. A `socketpair` can replace the pipes on POSIX with the same framing.

**Schema.** One schema file, `native/read-core/protocol.json`, defines every operation, header field and block. The Rust and Python bindings each load or generate from it, and a test fails when either binding drifts.

**Python side.** One writer lock serialises frames, so a request waits behind at most one frame. One blocking reader thread matches replies to futures by `id`, because Windows cannot select on anonymous pipes. Each future waits at most until its stage deadline.

Alternatives considered:
- **A Unix socket or a Windows named pipe** (writer spike item 11). Rejected: a rendezvous name needs an ACL and cleanup, and the parent already holds the child's pipes.
- **gRPC or Cap'n Proto.** Rejected: a code generator and a second runtime for one local client.
- **A PyO3 module.** Rejected by `move-store-hot-paths-to-rust` D1 and D2.

### D2. Python feeds the core, and the core opens no database file

The core never opens a database file. It receives only what Python reads. The reasons:
- **The canonical store.** In store mode the lexical catalogue is the canonical vault store. Its `TRUNCATE` checkpoint runs with `busy_timeout=0`, and an open reader keeps commits in the WAL (`collection_store/connection.py`).
- **Replaced files.** Sidecar rebuilds replace the live file with `os.replace`, and recall migration cuts over by moving a pointer. A reader holding the old handle keeps reading the unlinked file on Linux. On Windows the replace fails.
- **Bypassed guards.** Opens from another process would bypass `reserved_paths` and the store guard's trusted views.
- **SQLite parity.** A second SQLite library would have to read every FTS5 and file-format feature that the serving process's SQLite writes.

**Vector feed.** Today's cache-maintenance code keeps its reads and sends the rows to the core instead of filling Python's matrices.
- **Chunks.**
  - `_load_all_rows`, reached through `_prepare_corpus_matrix` and `_full_load_locked`, sends a staged load.
  - `_catch_up_cache`, `_advance_matrix` and `_patch_cache` send a staged `patch(from_token, to_token)` with its rows.
  - `_purge_cache_paths` sends a patch with no rows.
  - `unload_cache` and the idle reaper send `drop`.
- **Units.** `_load_unit_rows` and `_catch_up_unit_rows` move into the feeder. Unit coverage and the unproved set stay in Python, keyed by the same token.
- **CLIP.** `_load_all_rows`, `_patch_cache`, `_purge_cache_paths` and `unload_cache`.

**Frame contents.** A vector frame header names:
- the index kind and the vault;
- the sidecar role: `serving`, or `building` during a recall migration;
- the token, the space identity, the recall-policy identity and `dim`.

Rows carry a `u32` path id and a `u32` chunk index. Unit rows add the parent id and their opaque stamps, which the core returns unchanged. CLIP rows add the frame time as `f64`, NaN for a still image. Vectors cross as one `f32` block.

**Applying and refusing.** The core applies a patch only when its `from_token` equals the token it holds, as `_patch_cache` requires today. Otherwise it replies `stale_base`. That is an ordinary reply, not a fault (D8), and the feeder retries from the token that the core names. Load batches hold 512 rows (`MATRIX_LOAD_YIELD_ROWS`), with at most four batches unacknowledged. The core builds each load beside the live index and swaps it in at `commit`.

**Lexical feed.** The lexical index is content-addressed (D3), so it needs no change feed. Texts cross when a request names an identity the core does not hold. A background warm-up also sends them after start.

**Ids.** Python interns each path to a `u32` id per vault, and sends the path's bytes with its first use. Ids never cross as meaning: Python maps every returned id back to its path.

**Python's load seams refuse.** For a `rust` vault, Python's whole-index load seams raise: `all_vectors`, `_load_all_rows`, `_full_load_locked`, `_unit_vectors` and `ClipIndex.all_vectors`. A reader that the engine seam missed then fails its tests, instead of building a second resident copy.

### D3. Lexical statistics are content-addressed and exact by construction

The core moves today's algorithm into the child. It does not version catalogue states.

**The core keeps three structures for each vault:**
- **The term store.** For each `(path id, identity)` pair, the page's token count and its term counts. The identity alone is not enough: it hashes the page's content hash under the catalogue context, but the stemmed text also reads the page path (the title falls back to the file name, and withheld prose reads the owner path). So two pages with the same bytes, or a renamed page, have different texts under one identity. Today's code reuses term counts only for the same path and identity, and the core does the same. The core splits the stemmed text exactly as Python's `str.split()` does: on runs of whitespace, with no empty tokens.
- **Statistics entries.** Each holds an admitted corpus: its pages with their identities and row attributes, the postings (term to page ids with frequencies), the page lengths and the Okapi figures.
- **The last 16 admitted-set records** (D5).

**A request.** Python reads the catalogue rows at the caller's pinned snapshot, as it does today with `_catalogue_rows`, and computes two keys:
1. today's fingerprint over the admitted rows' path-and-identity frames;
2. a digest of the row attributes that the identity does not cover: `rowid`, `in_kb`, `in_vault`, `carried`, the navigation flag computed with `_excluded_rows_clause(navigation=True)`, and the status-label id. `_PageRow` holds no status today, and carry statistics read `p.status` in SQL. So `_read_catalogue_rows` gains the status column, which keeps it in the row state cached per snapshot instead of adding a read per request.

It sends both keys with the query.
- **Hit.** When the core holds an entry under both keys, it serves from it.
- **Miss.** On a miss it replies `need_rows`. Python then sends the admitted rows: path ids, identities and attributes. The core builds the entry from its term store. It reuses the newest entry of the same scope as a base, as `_admitted_bases` does today.
- **Unknown pages.** When the term store lacks some `(path id, identity)` pairs, the core replies `need_texts` with them. Python reads those stemmed texts in one query, as `_stemmed_texts` does today, inside the same pinned snapshot from which it read the identities. It sends each text with the path id and the identity of that snapshot, in a byte block. A text is therefore always stored under the identity that names it.

The `(path, identity)` pair changes with the text, and the keys cover every other input that the statistics read. So the core can only ever serve the caller's own snapshot, and no snapshot is ever unavailable. A cold core costs what today's first build costs, never an outage.

**Bounds.** The core holds at most 4 statistics entries per vault, the same as `_ADMITTED_STATISTICS_MAX`. The term store keeps the identities that a held entry references, plus the most recently used other identities, up to a byte budget. Status shows the budget and the bytes in use.

**What this removes.** The core needs no journal, epoch, boundary, overlay or retention window, and no reason to refuse a lexical stage other than a deadline or a fault.

The fingerprint still costs Python a pass over the admitted rows on every request, as it does today (D5).

### D4. Lexical candidate selection and ranking parity

**Which callers use the core's lexical ranking.** It serves the admitted branch only.
- `request_admission` sets `catalogue_ranking` when `release_walk_filter(...)` is `None` and the snapshot is complete. That needs an empty policy, no tombstones, unrestricted raw and connector access, and no collection-store route or bound-writer restriction.
- Under `catalogue_ranking` the owner ranks with FTS5 `bm25()`, and that path stays in Python.
- Otherwise every caller, owner or restricted, ranks with admitted Okapi, and the core serves it.

A vault's configuration therefore decides whether the core speeds up its lexical stage.

**The rule.**
```
pool       = admitted ∩ allowed? ∩ {scope = 1, identity ≠ none} ∩ ¬navigation? ∩ ¬raw?
candidates = { p ∈ pool : tf(p, t) > 0 for some t ∈ tokens }
result     = score_counts(candidates, tokens, k, filters)
```
Ties break on `(-score, path bytes)`.

**Why the candidates equal today's.**
- `score_counts` (bm25.py) already drops a page that holds no query token. It applies the term units, the corroboration groups and the minimum matched terms itself.
- So today's MATCH can only narrow further when `MATCH "t"` misses a page that holds `t`.
- A stem is a run of letters, numbers and marks after NFKC normalisation and casefolding. unicode61 keeps such a run as one unchanged token.
- A CI test proves that last claim for the SQLite and the Unicode tables that CI runs (D13). It is a test, not a runtime branch.

**Okapi parity.**
- The scorer reproduces `rank_bm25` 0.2.2, as today's Python admitted ranking does, in `f64` with the same order of operations.
- The idf floor averages over the admitted vocabulary in first-seen order, and the core keeps that order.
- The token list keeps its order and its duplicates.
- Lexical parity is exact: the same candidates, scores and order.

**Inputs that cross as data:**
- both keys and the scope;
- the admitted digest (D5) and the `allowed` ids;
- `tokens`, in order with duplicates;
- `k`, already resolved;
- `min_matched_terms` and the term-unit rows;
- `corroboration_tokens`, where none and empty differ, and `corroboration_groups`;
- the navigation and raw-material flags.

**Term budget.** Two calls run on one entry. The core first returns the frequencies of the measured stems. Python then chooses the query units as it does today, with `select_query_units`, `_term_units` and the excluded stems. A second call ranks. The language-specific unit rules stay in Python.

**Carry statistics** (`carry_term_statistics`).
- For each stem, the core walks the entry's postings in `rowid` order. It counts the hits that are admitted, `in_kb`, not navigation, not raw and carryable.
- It stops at `limit + 1` and keeps the first `limit` in sorted order.
- Python sends the shipped status-label class table as data. A page with a vault-defined label comes back to Python for classification, with a cursor to continue.

**What stays on SQLite in Python:**
- catalogue `bm25()` ranking, with its SQL corroboration;
- title contact (`title_fts`);
- trigram search;
- name mentions;
- unit-level lexical ranking (`_admitted_unit_statistics` and `bm25(unit_fts)`). Its corpus is a governance product built per caller, from selected interpretations, owner-only parents and ambiguous-reference rules.

### D5. The governance boundary

The core holds no admission logic, no policy and no registry.

**The admitted set.** Python decides the admitted set as it does today and sends its identity: the content digest of the sorted admitted paths. The core keeps the last 16 sets by digest. On a miss, Python sends the sorted ids. The digest keys statistics by the admitted relation's content, as the governance kernel requires. `Admission.identity()` names the caller instead, and it is absent for the owner under an empty policy, so it is not the key.

**Every candidate is decided again.** Each candidate that the core returns goes back through today's admission and receipt path before anything is released. Python counts any candidate that this second decision rejects. The core is never meant to propose one, so the differential test and the drill both require the count to be zero.

**Registries as data.** Registry behaviours, roles and learned cues cross as data in the request, never as constants in Rust.

**The canary.** The governance kernel's canary run enumerates surface commands, not engines. The canary and the read-surface equality checks therefore run a second time with `EVERMATTER_READ_ENGINE=rust`, in a managed runtime (`readiness.manage_runtime()`), because only the managed serving process honours `rust`. The client counts the reads that the core served, per operation. The run asserts that the core served every command read that touches an index, so the run cannot pass on the Python path. A core read that returned a withheld page through any command then fails it.

**Old debt.** The admitted-set digest and the D3 fingerprint still need Python to build and hash the whole admitted set on every request. The admission-caching work owns that cost. The drill reports it on both engines.

### D6. Vector, unit and CLIP reads

**Per-request filters.** Python sends the allowed set, the store-withheld set, the page cut's deny set and the stale paths. Each crosses as a digest, plus its ids on a miss. A cut reduces to a deny set: `keeps(p)` is true exactly when `p` is not in `cut.withheld`. The core masks before it scores, clamps `k` to the eligible rows with today's NaN guard, and reports `incomplete` when everything is withheld.

**Operations.** Each reply names the token it served, because Python builds `ChunkProof` from it.
- **`select_chunks` / `search`.** These return `(path id, chunk index, score)` and, when asked, `population_out` (the scores of every eligible row) as an `f32` block.
- **`best_chunks`.** Per page: the best score, its chunk index and the row count.
- **`search_many`.** Today it asks a lazy `admits` callable per file. It becomes score-ordered windows: Python applies `admits` and asks for the next window.
- **`dense_reading`, for activation's dense lane.** It replaces the lazy `best_of` and `best_rows` closures, which bind one immutable matrix. The first call returns a reading handle that pins its token until Python releases it or the request ends. Every later call on the handle reads that same token, including the later `best_rows` and `best_of` lookups that `recall_recording` makes on pages it chooses from the reading. When the pinned token is gone, a call on the handle replies `token_gone`, and the step reports `lane_failed`. The handle's calls:
  1. The first call takes the allowed and stale digests. It returns the score population of the allowed, non-stale rows, which the lane's threshold uses. It also returns the unmasked population over the whole matrix, for the chance floor.
  2. Python computes the threshold as it does today. The second call takes the threshold and the ids of the pages that Python names. It returns those pages' best scores and best rows, and every row at or above the threshold that lies outside `allowed`, each with its path id, chunk index and score. That second part is what the lane's `outside` set needs.
- **`vectors`.** It returns the raw rows for named ids, for `corpus_aware`.
- **`pairs`.** It returns the pairs of rows above a cosine threshold among named ids, for audit's contradiction sweep.
- **`search_semantic_units`.** It takes a per-parent admission bitmap. It returns the proposals with their ties, the bound on omitted scores and a completeness flag.
- **CLIP search.** It returns its hits and the chance band's inputs over every indexed image: the count, the median and the MAD.
- **`paths`.** It returns the indexed path ids, for the CLIP-orphan sweep.

**Freshness: no read waits for a load.** For each query, Python:
1. Peeks the sidecar token and checks the policy and space identities.
2. When the core holds that exact token, queries it.
3. For chunks and CLIP only: when the core lags within today's catch-up bounds, queries with the stale ids as a deny mask, as `require_resident_matrix` masks today, and wakes the feeder.
4. Otherwise reports the lane as cold or lagging, with a reason, and wakes the feeder.

**Units are served only at the exact token.** Today, unit reads serve at the exact read token and name admitted gaps through `incomplete_out`. Coverage and the unproved set must match that token. So a unit read on `rust` runs only when the core holds the exact token. Otherwise the lane reports `lagging`, and never masks.

**Behaviour change, named.**
- Today, unit and CLIP reads catch up or load fully on the request thread. Under `rust`, a cold or lagging unit or CLIP index makes its lane report cold or lagging while the feeder fills it.
- `_all_vector_snapshot` callers that join a load today change the same way: audit, unmanaged `corpus_aware` and non-deferred `select_chunks`.
- A sweep that cannot read reports `not_checked` with a reason, never an empty result. For example, audit's contradiction sweep returns `[]` today when it cannot read. Under `rust` it reports the sweep as not checked.

**Floating-point tolerance.** numpy's BLAS and Rust sum products in different orders, so vector scores can differ in their last bits. numpy already shows this between its own kernels. So the vector contract states a tolerance:
- Scores agree within `1e-5` absolute on unit-normalised vectors.
- Order agrees except among results whose scores lie within `1e-5` of each other.
- A threshold cut (the chance band, or a `>=` floor) can flip only for a score within `1e-5` of the threshold.

The differential test checks exactly this. Lexical parity stays exact.

### D7. Request reads first, with a progress floor for worker reads

The core runs two queues on one bounded thread pool, and each frame header carries its class.
- **Order.** A queued request read runs before a queued worker read. Worker reads come from the derived drain's advisory, warm-up and the sweeps.
- **Progress floor.** A worker read that has waited 2 seconds takes the next pool thread that becomes free, whatever requests are queued.
- **Staging.** Staged loads and patches are assembled on the core's frame-reader thread, never on a pool thread. Only the atomic swap holds an index's write side.

### D8. Supervision, faults and the cold fallback

Only the managed serving process (`readiness.runtime_managed()`) starts or uses the core. A one-shot command reads through the Python path (D10).

1. **Handshake.** Within 5 seconds of start, the child reports the schema hash and the build. A mismatch serves the vault on `python`, with reason `version_mismatch`.
2. **Liveness.** The parent pings every 5 seconds, whatever the load. The child's frame-reader thread answers the ping, not a pool thread. A ping with no answer within 10 seconds kills the child.
3. **Faults.**
   - These count as faults: an exit, a protocol error, a failed handshake, an unanswered ping, and a stalled pool. The frame-reader thread answers the ping whatever the load. Its reply carries the core's own progress: the count of completed reads and the age of the oldest queued read. When reads are queued and the core itself reports no completed read for 30 seconds, the pool counts as stalled. This measure comes from the core, so Python's own GIL waits never count.
   - These do not: a `stale_base`, `stage_unknown`, `need_rows` or `need_texts` reply, any missed deadline, and a reply that Python discards. Under the contended load this change targets, a missed deadline can come from Python's own reader thread waiting for the GIL, or from a cold first build. Counting it as a fault would restart a healthy core, drop its indexes and cause more misses. Missed deadlines degrade their stages and are counted in status.
4. **Restart.** After a fault, the parent restarts the child after `backoff.capped_doubling(2.0, 300.0, …)`, as the media worker does. It feeds the vector and CLIP indexes again off the request path. Their lanes report cold until they fill. Lexical needs no feed; its first requests cost a first build.
5. **Fallback.** Three faults within 10 minutes switch the affected vaults to the Python read path.
   - A fault that one vault's frame caused, such as a caught panic or a protocol error in that frame, switches only that vault.
   - The switch holds until the setting is written again or the service restarts.
   - Each restart refeeds every vector index, and a poison row fails again on each feed. So a third fault in the window means the vault has spent most of it degraded.
6. **The cold fallback.** On a switch, the core drops the vault before Python loads anything. Python then loads lazily, as it does today. Python builds no resident copy while the core serves, so only one copy is ever resident. A fallback's peak is the time Python takes to load, as on a cold start today.
7. **Stop.** At a managed stop, the parent closes the child's input, then terminates and kills it after a grace period.

### D9. Visible degradation and status

**Lexical.** A stage the core cannot serve in time returns a catalogue result with no rows and a readiness status that names the engine and the reason. A missed deadline uses today's deadline status, so the existing abstain paths fire. Callers record the stop as they do today (`note_stopped`, `note_truncated`), which fills the response's `budget` block and the call-ledger entry.

**Vector and CLIP.** These use today's `CorpusMatrixCold`, `degraded_out` and lane statuses, with a reason: `cold`, `lagging`, `deadline` or `fault`. The find trace's `backend` field names the engine.

**Status.** `resource_status.collect()` gains `caches.read_core`, which `evermatter status` and the terminal UI show.
- **Per vault:** the setting, the engine in use, the fallback reason, the faults in the window, the restarts and the child's pid.
- **Per vector index:** the held token, rows, bytes and feed lag.
- **Per lexical store:** the entries, the term-store bytes against its budget, and the hit, `need_rows` and `need_texts` counts.

A value that cannot be read shows as unknown, never as zero.

### D10. The per-vault setting

The machine config gains `read_engine`, a map from `state_paths.vault_state_key()` to `python` or `rust`.
- A missing entry means `python`.
- An invalid value reads as `python`, and status names the reason.
- The reader memoises the value by the file's signature, as `store_mode_for_reads` does. A change takes effect without a restart.
- An `EVERMATTER_READ_ENGINE` environment value overrides it, for tests, drills and the canary run.

**Who honours it.** Only the managed serving process honours `rust`. A one-shot CLI command on a `rust` vault reads through the Python path, with today's results and today's cost. One command never starts a core for its own lifetime.

**Switching back.** Switching back to `python` needs no data conversion, because the core holds only derived state.

### D11. The memory bar and named copies

For each `rust` vault, the core replaces Python's resident chunk matrix, unit matrix, admitted postings and statistics, and CLIP matrix. D2's refusing load seams keep Python from building them again.

These stay outside the core as named copies, and the drill's memory figure counts them:
- `sensed_model`'s cosine cache, up to `MAX_COSINE_UNITS` vectors;
- the claims matrix (`_ClaimCache`), which no request reads;
- the projection runtime's projected indexes, used for governed projected serving only;
- `recall_migration`'s shadow index, used during a migration only;
- a restricted caller's request-local corpus statistics in `working_set`, which are not resident.

The core follows today's residency policy, so under `service-v1` chunks stay disk-scored and Python reads them as today.

### D12. Packaging, release and CI

**The companion.** The core ships as the binary of a companion distribution, `evermatter-native`, built by maturin with `bindings = "bin"`.
- **Wheels:** manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64.
- **The main distribution** stays a pure wheel, and its sdist needs no Rust.

**Not an extra.** `move-store-hot-paths-to-rust` D5 named the companion as an extra. This change does not declare one. The release's lock cannot resolve a companion version that is not yet published, and the handshake (D8) accepts only the exact build. Instead, the managed install and the images install `evermatter-native==<release>` as a second, pinned requirement:
- only when a published companion wheel matches the platform;
- never from source.

Every shipped install line writes `<exomem-release>` where the version goes. Without the companion, `rust` serves on `python` with reason `not_installed`.

**The release.** `build-artifacts` gains a per-platform matrix for the companion. The companion follows the release's existing rules: recovery of a missing artifact, attestation, qualification and licence notices for its statically linked crates. Every image installs it from the release's own wheels through `--find-links`.

**CI.**
- `ci.yml` builds the core once per run, with a cached cargo build. It builds only when the pull request touches the paths that the engines share, and passes the binary to the jobs that need it. Those paths are `native/`, the Python client, `lexstore.py`, `bm25.py`, `embedding_index.py`, `clip_index.py`, `find_candidates.py`, `working_set.py`, `working_set_runtime.py` and the differential test.
- On those pull requests the differential test and the `rust` canary run in the PR tier. Every push to `main` runs them too.
- A `rust-read-core.yml` workflow runs `cargo test` and `cargo clippy` on changes under `native/` and on manual dispatch.

### D13. Proof

**The gain bound (first, before the crate).** An `oracle` engine answers the index stages from a recording of a warm `python` run, at no cost in the serving process. The contention drill runs `python` against `oracle`. That bounds the gain that any core can deliver, using only the engine seam and the drill.

If the oracle's activation p95 under load is not at most 0.7 times the `python` p95, the work stops before the crate. The figures and their cause go to the owner, who decides the next step.

**The differential test.** It builds a scratch vault and runs every core operation on both engines. It requires:
- equal lexical candidates, scores, order and incomplete flags;
- vector results equal within D6's tolerance;
- zero candidates rejected at Python's second decision.

It covers:
- restricted callers, authorization sessions, tombstones and Records;
- the caller's own writes and released cuts (`cut_admitted`);
- withheld rows and stale paths;
- catalogue-routed requests;
- a snapshot pinned while a write lands.

It extends `tests/test_admitted_ranking_equivalence.py`.

**The tokeniser test.** Every NFKC-casefolded word made of letters, numbers and marks tokenises to itself under `_FTS_TOKENIZE`, on CI's SQLite and Unicode tables.

**The contention drill.** This change owns it. Another change may reuse it.
- **Corpora:** a scratch vault built from the Zipf and unspaced-script corpora.
- **Mix:**
  - an owner activation in store mode with tombstones, so that the admitted branch serves;
  - a restricted activation;
  - a find;
  - a save acknowledgement.
- **Background load, defined here:**
  - two upload threads;
  - the derived drain;
  - a warm-up pass;
  - one pure-Python busy thread at the service's switch interval.
- **Engines and pairing.** Each repeat runs both engines on one runner in A/B or B/A order, alternating across five repeats.
- **Reports:**
  - per-stage p50 and p95;
  - per-stage served share;
  - the count of candidates rejected at the second decision;
  - the feed's GIL time;
  - the cost of sending the admitted sets and `population_out`;
  - admission's whole-set cost on both engines;
  - the peak resident memory of the serving process and the core against a Python-only baseline;
  - the Python CPU per request against a sub-second budget.
- **With and without admission caching.** It runs both once that work has merged.

**The bar.** Each figure is the median of the five pairs.
- For activation and find under background load, the `rust` p95 is at most 0.7 times the `python` p95, and the slowest `rust` repeat beats the fastest `python` repeat.
- Each index stage serves at least 95% of its requests on `rust`. A degraded or refused stage counts as not served, so degrading cannot meet the bar.
- No candidate is rejected at the second decision.
- Peak memory stays at most 1.1 times the baseline.

**The stop rule.** No real vault switches to `rust` before the drill meets the bar, and the companion is not released before it. A miss records the figures and their cause. The merged code stays off, because `python` is the default. The owner decides whether to iterate or remove it.

## Risks / Trade-offs

- **A cold core rebuilds lexical entries on first use.** → The cost equals today's first build after start, and a background warm-up sends texts after start.
- **Tokeniser parity.** A service interpreter whose SQLite or Unicode tables differ from CI's could tokenise differently. → The tokeniser test runs in CI on each supported runner, and the differential test catches a mismatch for the corpora it covers.
- **The feed costs GIL time.** → The vector feed replaces today's cache fills one for one. Lexical texts cross only for identities the core lacks. The drill measures both.
- **Unit and CLIP lanes change on a cold or lagging index** (D6). → The lane reports why, and the feeder fills the index.
- **A second process.** It adds memory, a supervisor and a failure mode. → The child starts only for `rust` vaults in the managed service. Its memory replaces Python's copies, and the fallback is cold.
- **Pipe throughput for vectors.** → A full vector feed crosses the pipe once per start, in bounded batches with acknowledgements, off the request path.

## Migration Plan

1. Build the engine seam, the `oracle` engine and the drill, then measure the gain bound. Stop if it misses (D13).
2. Merge the core and the integration with every vault on `python`. Nothing changes until a vault selects `rust`.
3. Run the contention drill with CI's core binary.
4. Only when it meets the bar: release the companion, with the images and the managed install, and switch the owner's vault to `rust` on the personal service.
5. Undo: set the vault to `python`. The core drops the vault, and Python loads lazily.

## Open Questions

None that block the build. Enabling Cloud cells, and removing the Python index code once every vault runs `rust`, are later decisions.
