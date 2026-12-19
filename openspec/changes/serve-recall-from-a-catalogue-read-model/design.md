## Context

Four recall paths repeat whole-catalogue work on every request:

- **Activation's task entries.** `working_set._task_entries` reads every row of `ContextCatalogue.task_entries()`. It tests each with `context_views._admits`, then `_released` tests the survivors against the release and access-policy legs. `task_candidates` then builds `by_path` and `allowed` from the result and passes `allowed` to the text, vector and method lanes.
- **Activation's text lane.** `task_context_text` calls `lexstore.search_bm25_result` with `admitted_paths=allowed` and no query context. `LexicalStore._admitted_corpus_statistics` then sorts and hashes the set on every call to key its cache.
- **Search and ask_memory.** `_bm25_query` decides the admitted set per request in `_request_admitted_paths`, then ranks on admitted statistics.
- **Carry.** `carry_term_statistics` decides the admitted set the same way, then counts each stem over the carryable pages.

Every input of this work changes only with a commit, a policy change or a registry change. Two catalogues hold it:
- The lexical catalogue has a bounded change journal (`lexstore._journal_position`, `_changed_paths`).
- The context catalogue has a generation token but no journal.

`published_admission.Admission` names a caller's verdict inputs: `identity()` closes over policy, grants, audience, purpose, boundary and tombstones. `decide(path, publish)` marks a verdict `page_local` when it reads only the identity and the page's own bytes.

### What a profile showed

This section names the work that the request thread repeats on every request, and what each item decides for the design. The measurements behind it stay in private evidence.

1. **Task entries.** Most of the stage reads catalogue rows and builds `TaskEntry` objects. The rest is the release filter's ownership test per page. `_admits` costs almost nothing for the owner, whose `sees` is None. No rendering happens in this stage.
2. **The owner's release filter has no identity.** With an empty policy and no bound writer, `egress.release_walk_filter` returns the `_marker_owned_paths` wrapper lambda. It has no `admission`, so `admission_of` returns None. `_request_admitted_paths` therefore already takes its `identity is None` branch. It decides every collection-owned page per request, and the published plan never serves the owner.
3. **Lexical work beside FTS5.** Besides its FTS5 statements, the stage walks the admitted set, builds postings per request (`CorpusPostings.counted_from_page_terms`) and runs one document-frequency count per token. It also decides each collection-owned page per request.
4. **Vocabulary delta.** `registry_history.versions` and its snapshot admission run on every call, for every registry. That work does not depend on the session.
5. **Skills.** The time sits in `egress.classify_units`, the per-unit release of the listing's candidates. `skills_extension.list_skills` is not on the activation path.
6. **Outside the catalogue.** Per-path governance work, which no catalogue walk causes, is a separate cost that a governance batch removes. The policy is loaded again for each decision. Each container-parent binding and each canonical collection read opens its own read. Collection manifests are discovered per request, and each lead's projection rechecks its release.
7. **Contention.** Each stage pays for its waits on the interpreter lock. Python time removed from the request thread therefore also removes its waits, whichever stage it leaves.

Item 6 is not catalogue work, so this change does not own it (Non-Goals). The read model carries the gain of items 1 to 5.

`move-store-hot-paths-to-rust` sets the rules for native code in the serving process. Its D1 forbids SQLite in the module and requires the GIL released for the whole call. Its D5 defines the optional companion distribution.

## Goals / Non-Goals

**Goals:**
- At a held generation, no request walks the catalogue or the admitted set in Python. The restricted rung's projection is the one stated exception (D4).
- Every verdict, lead, missing reason and link list stays exactly as today.
- `activate_context` wall time improves under concurrent recall and writes, and search and ask_memory do not regress (D10).
- The read model replaces Python caches and stays within a memory bound per vault and per process (D8).

**Non-Goals:**
- Changing an admission, release or access-policy rule. Python keeps every verdict.
- The per-path governance costs of item 6. The governance batch owns the policy reload, the per-read connections, manifest discovery and the per-lead projection check. D10 measures this change on top of that batch.
- File-mode vaults. A file-mode vault has no canonical snapshot identity and no `txns` log, so it serves from today's path (D9).
- The tokenizer, the encoder, numpy and any ranking formula.
- The link graph's compile. The read model reads the compiled snapshot.
- The garbage-collector freeze and the activation index's incremental update. The earlier batch ships both (D7).

## Decisions

### D1. One component: the catalogue read model

The read model is one component with one interface, `catalogue_read_model`. It holds per generation:
1. **Page table.** Page ID (below), path, path order rank, scope, navigation and raw-material flags, lifecycle class, a store-held flag, the owner collection and the generation of the page's last change.
2. **Entry table.** Each context-catalogue entry's ID, page ID, anchor kind, ref, title and status.
3. **Verdict bitmaps.** Per admission key, the admitted pages, the released task entries and the carryable pages (D3).
4. **Statistics.** Per admission key, the admitted page count, the total length, document frequencies and the Okapi figures (D5).
5. **Postings.** Stem postings with term counts and per-page lengths, for pages, titles and method units (D5, D8).
6. **Link adjacency.** Page-level edges from the compiled graph snapshot, at its own snapshot identity.

**Page IDs.** The lexical rowid cannot serve as a page ID. Each save deletes the page's rows (`vault_store/derive.py`), and `lexstore._insert_row` returns a new rowid. So the read model interns paths:
- It gives a path an ID when it first sees the path. Within one ID epoch, an ID names one path, and a path has at most one ID.
- A save keeps the ID. A delete tombstones it: its bits clear in every bitmap, and its terms leave the statistics. A page that returns to the same path revives its ID.
- A rename is a delete of the old path and an add of the new path. The store audit log names both paths of a move (`StoreSnapshot.pages_changed_since`). The new path takes its own ID, so no verdict moves from one path to another.
- When tombstones reach a quarter of the IDs, a bulk pass compacts them into a new ID epoch, published by the swap (D2). A vault whose tombstones reach half serves from today's path until that pass publishes. The ID space therefore stays within twice the live pages.

Python implements this interface first (the Python read model). The Rust core implements it again (D8). Both hold the same bitmaps and generations, so the fallback between them changes no verdict.

Alternatives considered:
- **A native scoring call only.** Rejected: the profile puts the time in admission, rows and recounts, outside scoring.
- **A per-request admitted-set handle without a key.** Rejected: activation would register and recount on every call (F2).
- **tantivy.** Rejected: its BM25 uses whole-index statistics and another idf formula.

### D2. Generations, the follower and the bulk load

**Generation.** A generation names five values, which a request reads once from its pinned snapshots:
- the canonical snapshot identity: the store's `store_id` and `instance_id`, the pair that `vault_store.kept.Kept` already keys on;
- the store audit point (`read.audit_point`), which moves with each page commit;
- the lexical catalogue's change-journal position;
- the context catalogue's change-journal position;
- the newest `txns` row of the collection store (`connection.pin_commit`).

Adopting a replica writes a new `instance_id` (`collection_store/owner.py`), even at the same head. A new identity starts a new generation line with a bulk load. No state of the read model keys on the recall checkpoints of `_snapshot_generation`: a store-mode vault seeds no file registry, so those keys can stay fixed across an adoption.

This change adds to the context catalogue the same bounded journal and triggers that the lexical catalogue has. The sidecar is disposable, so its schema-version wipe installs the journal.

**Collection positions.** The collection store's writer stays unchanged. Each commit already writes a `txns` row with its `collection_id`, and a manifest change commits one too. At each wake the follower reads the rows after its last `txn_id`, by the primary key, and names the collections that moved. Its cost follows the commits since the last wake. Only those collections' pages are re-decided (D3).

**Immutable swap.** The follower builds generation n+1 beside generation n. Every array of the read model is chunked, and n+1 shares each unchanged chunk with n. A commit copies only the chunks that its changed pages, entries and terms touch. The follower publishes n+1 by one atomic reference swap. A reader never takes a lock and never sees a partial generation.

**Pinning.** A request reads the five values once, at its start. When the newest published generation matches, the request pins it for its whole life. Every lane of that request reads the pinned generation. When it does not match, the request serves from today's Python path (D9).

**The follower.** One thread per vault follows the two journals, the audit log and the `txns` rows:
- It wakes after each commit in this process, and when a request finds a newer position.
- It runs at request priority, outside `foreground_priority.bulk()`, so load never parks it.
- Its work per wake is bounded in D3 and D5: changed pages, their dependants and the moved collections' pages, times the live keys.
- When `_changed_paths` or `pages_changed_since` cannot vouch for a gap, it schedules a bulk load instead.

**Bulk load.** The first load, a load after a gap and a load for a new canonical identity each run as a `foreground_priority.bulk()` pass. Requests serve from today's path until it publishes. A compaction also runs in bulk scope, from one pinned generation, while that epoch keeps serving. The follower then applies the commits since that generation to the new epoch before the swap. The load pins one read snapshot of each catalogue, which holds the write-ahead log until the load ends. Status reports the load's duration, so that retention cost stays visible.

### D3. The admission key and the verdict bitmaps

**Legs.** `working_set._admission_legs` gives each request three legs: `sees`, `page_visible` and `indexable`. The key holds one component per leg, plus the registry and overlay revisions (`rederive.recorded_revisions`). Each generation holds the bitmaps of the live keys.

**Components.** Each leg shape has a defined component:

| Leg value | Component | Where its bits come from |
|---|---|---|
| None (the owner's `sees`, an unrestricted leg) | `ALL` | Every bit is set. |
| A predicate whose `Admission` has an identity (`CallerRelease`, `AdmittedPredicate`, a `ReaderView` over one) | `identity()` | Python decides with `Admission.decide`. |
| `CutRelease(cut, keep)` | `("cut", cut.cut.digest, purpose, component(keep))` | Store-held pages: membership in the cut's paths. Other pages: `keep`'s bits. |
| The marker-owned wrapper of `release_walk_filter` | `("owned", keep's request identity, component(content_ok) or ALL)` | Owned pages: `keep`'s bits. Other pages: `content_ok`'s bits, or set. |
| `access.indexable_filter` | `access.policy_fingerprint` | Python decides with the filter. |

The digest names the cut's released set, never its revision, so an unchanged release keeps its bitmap across commits. The store-held flag comes from the page table at the pinned generation. The generation's audit point fixes the store's pages, so the flag and the cut agree.

**The owner gets a key.** The wrapper exists only under an empty policy without a bound writer. There `keep.identity()` is None, because owned pages read live collection state that no publication names. The read model names that state through the collection positions and the release records (below), so `keep`'s request identity (`_release_admission_identity(within_request=True)`) suffices beside them. `content_ok` takes the identity of `content_admission` for the same caller. This change gives the wrapper an `admission` with the component above. `admission_of` then returns it, and `_request_admitted_paths` takes its published branch for the owner.

**One verdict store.** Today the published branch keeps a second store. `_published_plan` and `_publish_verdicts` keep page-local verdicts per scope and identity, and drop each one whose page signature changed. When the read model serves, its bitmaps are that plan's storage:
- The published branch reads the key's bitmap at the pinned generation. Python decides only the key's undecided pages.
- `_published_verdicts` and `_page_signature_maps` stay empty, so the follower's re-decision by class is the one invalidation rule.
- The follower keeps a page-local verdict under today's rule only: the page's bytes still match its row (`_page_unchanged_since`). Otherwise the bit stays undecided.
- The branch walks no candidate. `context.admitted_paths` becomes the handle (D4), and the catalogue-ranking check compares two bitmap counts.

**Ownership.** The page table's owner collection comes from the collection declarations. It keys on their revisions: each collection's ID, manifest path, source path, layout and manifest hash. `ownership._indexed_declarations` keys its parse on the same tuple. A manifest change commits a `txns` row, so the follower rereads the declaration rows of the moved collections alone. When a row changes, it reassigns owners in the old and new regions and re-decides those pages. Each region (`authority._owned_regions`) is one path or a prefix range of the sorted path index, so no step walks. No state keys on the ownership generation alone.

**Unkeyed legs.** A leg whose component is None gets no key. That happens under a blocked policy, an unresolved principal, an authorization session, a bound writer or an unavailable boundary. An authorization session reads time, so no generation can name it. These requests run today's path whole, and status counts them by reason. D10 caps their share, so task 1.6 first counts how many live callers carry a session.

**Verdict classes.** Python decides every bit with today's code. Each verdict falls in one class, and the class names what the follower re-decides:
1. **Page-local** (`page_local` true). It reads the key and the page's own bytes. The follower re-decides it when the page changes.
2. **Collection-held.** The page sits in a collection's placement layer (`ownership.relevant`), so the collection store decides it. The follower decides it inside `SnapshotHandle.tracks_release`, which records the inputs that the release read. A record that names collections alone keeps the verdict until one of them moves. A record that names the whole vault re-decides on any move.
3. **Dependent.** A verdict that reads another named path: an anchor's ref or plan rows (`anchor_visible`), or a container parent (`parent_binding_for_path`). The follower re-decides it when a named path changes, or when a collection that its release record names moves.
4. **Live.** A verdict that reads an authorization session, a grant, a bridge or a RAW companion. So is a release record that names held rows, derived positions, titles, views or files: those inputs change without a `txns` row. So is a verdict that met an unavailable store, as `judge_kept` treats it. The key marks the page undecided, and Python decides it on each request, as today.

The page table records each verdict's class and the collections its record names. So the follower finds the dependants of a change by index, not by a walk.

**Per-commit bound.** For each live key, the follower re-decides the changed pages, their dependants, the pages whose records name a moved collection, and the entries that name them. The page table indexes pages by owner and by named collection, so a commit to one collection re-decides that collection's pages alone. An LRU bound caps live keys (D8).

**Invalidation by key.** A policy, grant, registry or alias change moves a key component. The old key's bitmaps drop out of the LRU. The next request with the new key decides every page once.

### D4. The admitted set as a handle

`_task_entries` returns an `AdmittedSet` handle, not a list of entries. The handle holds the key and the pinned generation. It answers:
- `path in handle`, through the page table's path index and the released-entry bitmap;
- `len(handle)`, from the bitmap's count;
- `handle.entry(path)`, which builds one `TaskEntry` from the entry table;
- `handle.key`, which lexstore reads in place of a path set.

`task_candidates` builds neither `by_path` nor `allowed`. Its `add` tests membership and builds an entry only for a path that a lane offers. Rendering therefore touches the leads alone. The budget checkpoints stay in the loops that remain.

Each lane takes the handle:
- **Text.** `search_bm25_result` reads statistics and the admitted rung by `handle.key` (D5). It sorts and hashes nothing.
- **Methods.** `search_method_units` passes the handle as its allowed, admitted and released parent sets. Lexstore keys the unit statistics by `handle.key`.
- **Vector.** The lane keeps a page-ID array: each resident matrix row's ID, looked up by the row's path. It keys on the matrix's identity (`epoch`, `generation`, `instance`) and the ID epoch, and is rebuilt when either changes. Within an ID epoch an ID names one path, so masking rows with the bitmap equals today's path test. A row whose path has no ID tests its path, as today, and stale rows stay out.
- **Routing.** It keeps `caller.visible`, as today, or membership in the handle for a restricted caller.

**The restricted rung.** A caller without full source access projects each allowed page to build its released corpus (`task_context_released_corpus`). A projection reads container parents, method pages and the semantic index, so it is not a function of its page alone. This rung keeps its per-request projection, bounded by `TASK_CORPUS_MAX_BYTES`. Status counts the requests that take it.

### D5. The postings engine and the rungs that keep MATCH

The engine ranks admitted callers on the bitmaps and statistics of the request's key. The figures follow `rank_bm25.BM25Okapi` 0.2.2: k1 1.5, b 0.75 and the epsilon floor. Ties order by path order rank.

**Incremental statistics.** The follower keeps per key the admitted count, the total length and document frequencies by term id. A key that withholds few pages keeps frequencies over its withheld pages and subtracts them from the whole catalogue's. Each changed page adjusts only its own distinct terms.

**The idf floor.** The floor is a quarter of the mean idf over the vocabulary. Each key also keeps a histogram: for each document frequency, the number of terms that have it. The floor is then `math.fsum` over the histogram's entries. Its cost per commit is the number of distinct frequencies, which never exceeds the admitted page count.

**Tolerance.** Today's code sums idf in first-seen order. `math.fsum` is correctly rounded, and a sequential sum over V terms errs by at most (V-1)·2⁻⁵³ times the sum of absolute values. So the floor, and a score that uses it, differs by less than 1e-9 relative for any vocabulary below 2²³ terms. Every other figure is computed by the same expression as today and is equal. Candidates are equal. Parity gates on lead differences, not on score bits.

The engine serves these reads:
- the admitted rung of `_bm25_query`, which today runs `_pool_matches(ranked=False)` or the `ranked_rows` MATCH only to select candidates;
- `carry_term_statistics`, over the carryable bitmap;
- `title_contact_paths_result`'s candidates, before today's lifecycle check;
- the admitted method-unit search;
- `read_connections` adjacency, restricted to the admitted bitmap. Python still re-resolves the edges that a reader view requires.

These rungs rank with FTS5 `bm25()` and keep their MATCH:
- the catalogue rung of `_bm25_query`, for a caller whose admission withholds nothing: the corroborated statement, `_pool_matches(ranked=True)` and the `LIMIT` statement;
- the ranked catalogue statement of the method-unit occurrence search over `unit_fts`.

The engine supplies the catalogue rung's pool from the page table, so `_stored_page_rows` leaves that rung.

### D6. Two keyed caches

The profile places repeat work in two results whose session-independent part has known inputs. Neither keys on the generation, so a save to an unrelated page keeps both.

- **Vocabulary additions.** `vocabulary_delta._additions` with `after=""` gives every addition in the window. It reads registry history files, not the catalogue. Its key holds the caller's leg components (D3), the policy and tombstone plane, the window's first day and each admitted registry's `effective_digest`. The entry also records each registry stem's kept version names and file identities (`registry_history._snapshot_names`). A version's name holds its moment and a prefix of its replaced state's hash. A request lists those directories, one read per stem, and the entry serves while every list matches. Each request then keeps the rows newer than its session's acknowledged stamp, and `_fit` fits them to the room left. `bootstrap.added_entries` keeps a row only when its stamp is newer than `after`, so the filter after the cache gives the same rows.
- **Skills listing.** `skills_context.compile_listing` without `known_generation` gives the candidates, their unit verdicts, the block and its generation. It never reads the turn. Its key holds the caller's leg components, purpose, restriction and `native` set, the conventions revision and the membership inputs that `egress.HeldVerdicts` names. The entry records what it read:
  - the pending set, and each candidate's path and source signature;
  - each page that a unit's text links;
  - each listed Records collection's manifest hash and position;
  - the collections that the unit verdicts' release records name.

  The follower keeps a listing position. It moves only when a journal names a skill file or a Records manifest, so a new or removed skill reaches the cache. An entry serves while that position, the pending set, its linked pages' last changes, and its collections' hashes and positions are unchanged. Each request then applies `known_generation`, `behind` and the turn items.

**Hit rate.** An addition entry drops only on a registry save, a new window day or a plane change. A listing entry drops only on a skill or manifest save, a linked page's save, or a commit to a listed collection. The request's check reads the recorded inputs alone, so its cost follows the listing's size and the registry count, not the catalogue's. Status reports each cache's hits and drops by reason.

Each cache holds one entry per key and drops it on a key change. A caller whose legs have no key (D3) computes both results per request, as today. The released projection gets no cache: D4 states why it is not a function of its page.

### D7. The activation index and the garbage collector

The activation index becomes the follower's second consumer. It receives each generation's changed paths and runs its incremental update. The earlier batch ships that Python update, which replaces the whole stored-catalogue read in `working_set_index.update`. This change only moves its trigger onto the follower.

The earlier batch also freezes the heap at the end of the store-mode warm-up, with tuned thresholds. Both arms of this change's bar run with it.

### D8. The Rust core and the memory bound

The crate `native/catalogue-read-model` builds a PyO3 `abi3-py311` module in the companion distribution (`move-store-hot-paths-to-rust` D5). It holds the page and entry tables, roaring bitmaps, statistics, postings and adjacency. It opens no SQLite file. Each call releases the GIL for its whole length and never calls back into Python. Python passes stems, never text, so Python's tokenizer defines every term.

**What each engine holds.** The Rust core holds full postings. The Python read model holds no full postings. It keeps postings only for queried terms, within today's `bm25.POSTINGS_SLOTS_MAX` slot bound, and reads the rest from FTS5 as today.

**Memory model.** For one vault, with P live pages, I ≤ 2P page IDs (D1), N entries, K live keys, S page-word slots and L edges:
- page and entry tables: I times a fixed row plus the path bytes and each page's named collections, and N times a fixed row;
- bitmaps: three per key, each at most I or N bits;
- statistics: per key, one counter per term on its smaller side, and the histogram;
- postings: S slots at a fixed width in the core, or the bounded queried slots in Python;
- adjacency: L edges at a fixed width.

Each structure counts its own bytes as it grows, so the read model knows its size exactly, without sampling resident memory.

**Caps.** Two settings bound the total:
- `EVERMATTER_READ_MODEL_MAX_BYTES` caps one vault. The key LRU evicts keys first. A vault whose tables and postings alone pass the cap serves from today's path.
- `EVERMATTER_READ_MODEL_PROCESS_MAX_BYTES` caps every vault in the process. It evicts the least recently used vault's read model, which reloads in bulk on its next request.

A hosted cell with many vaults is therefore bounded by the process cap, not by the number of vaults. When a cap fires wrongly, the evicted vault keeps today's speed. Status names each eviction and its reason. Task 2.6 sets both defaults from the memory model and records them in the runbook.

**Replace, not add.** When the read model serves, `_published_verdicts` and `_page_signature_maps` stay empty (D3). When the module is present, Python also drops the caches that the core replaces: `_PAGE_STATISTICS` kept statistics and postings, the `_CatalogueRows` page map and the activation index's stored-catalogue copy.

**Missing wheel.** A platform without a companion wheel serves from the Python read model. Release never fails on a missing wheel; status reports it.

### D9. The switch, the fallback and parity

`EVERMATTER_READ_MODEL` takes four values:
- `off`: today's paths serve. This is the default until the bar passes.
- `python`: the Python read model serves.
- `native`: the Rust core serves, or the Python read model when the module is missing.
- `parity`: the read model and today's path both run, today's answer serves, and each difference is recorded.

Seven cases serve from today's Python path with identical verdicts: a file-mode vault, a generation mismatch, an engine error, an unkeyed leg, a passed vault cap, a vault the process cap evicted, and an ID space at its tombstone bound (D1). A missing module serves from the Python read model. Status counts each fallback by reason. Each span names the path that served. A parity record names the lane and the differing pairs, never page text.

### D10. The bar

The private load sweep runs one build with the switch off and on, in paired alternating runs. That build already carries the governance batch, which removes item 6's costs. So the `off` arm is the governance batch, and the bar measures this change's gain on top of it. Each run drives four lanes at once:
- two lanes run `activate_context` over the turn set;
- one lane runs search, and one runs ask_memory, over the query set;
- a writer commits at a live-like rate, which the private evidence defines.

The bar passes when every condition holds:
1. `activate_context` wall p50 and p95 fall beyond the runs' spread.
2. Search and ask_memory wall p50 and p95 do not rise beyond the spread.
3. The `lexical.query` span wall of search and ask_memory falls beyond the spread.
4. The no-lead rate of activation, and the empty-result rate of search and ask_memory, do not rise beyond the spread.
5. A parity run over the turn set and the query set shows zero lead and result differences.
6. Fallbacks serve fewer than one request in ten with the switch on.

The sweep reports body and process CPU, voluntary context switches and resident memory per vault. They do not gate. Process CPU includes the follower and the core, so no cost hides. Numbers stay in the owner's private evidence.

Each task group in `tasks.md` runs the same bar. The `native` value becomes the default only when it also beats `python` on activation wall p95 beyond the spread.

## Findings and their invariants

Each finding maps to one invariant. The proof column names where each path holds it: activation (A), search (S), ask_memory (Q) and carry (C).

| Finding | Invariant | Proof on every path |
|---|---|---|
| F1. The entries walk stayed; D4 still rendered every entry; `by_path` and `allowed` remained. | At a held generation, no request walks the catalogue or the admitted set in Python, except the restricted rung's projection. | A: the handle replaces the list, and lanes test membership (D4). S, Q: the published branch reads the key's bitmap, its only verdict store, and walks no candidate (D3). C: the carryable bitmap (D5). A span counter of Python verdict calls and entries built reads zero for unchanged pages, on each path. |
| F2. Activation had no per-generation handle. | Statistics and bitmaps exist once per generation and key, and every path passes the key. | A: the handle carries the key (D4). S, Q: the query context yields it (D3). C: the carry lane reads it. A second request at one generation shows no statistics build on each path. |
| F3. The bar could pass while recall stayed broken; search and ask_memory had no gate. | The bar gates user-visible outcomes of every recall path under one concurrent load. | D10 gates A on wall and no-lead rate, S and Q on wall, lexical wall and empty results. C runs inside A and S. Parity covers the turn and query sets. |
| F4. The feed parked, every save staled every handle, and a lock blocked readers. | A request never waits on the follower, and readers take no lock. | D2: the follower runs outside bulk scope and swaps immutable generations. D9 counts mismatches, and D10 caps their share. This holds for A, S, Q and C alike. |
| F5. The catalogue rung still needs MATCH. | A rung that ranks with FTS5 `bm25()` keeps its MATCH, and only Okapi rungs move. | D5 names both lists. S, Q: an unrestricted caller keeps the catalogue rung. A, C: admitted rungs move to the engine. |
| F6. Memory was added, and a missing wheel failed releases. | The core replaces the caches it covers, and no release depends on a wheel. | D8 drops the replaced caches. A missing wheel serves A, S, Q and C from the Python read model. |
| N1. Cut legs had no admission; the owner's leg had no identity. | Every leg shape that `_admission_legs` builds has a key component. | D3's table keys `None`, admissions, `CutRelease`, the marker-owned wrapper and the indexable filter. A, S, Q and C build their legs through the same release filter. A test activates, searches, asks and carries as the owner and as a cut reader, and counts zero unkeyed fallbacks. |
| N2. Okapi figures copied a vocabulary map and re-summed the floor per key per commit. | Per-commit statistics work is bounded by the changed pages' terms plus the distinct frequencies, per live key. | D5: counters by term id, chunked copy-on-write (D2) and `math.fsum` over the histogram, with the stated tolerance. A, S, Q and C read the same figures by key. A test commits one page and counts the terms touched. |
| N3. The skills cache named the wrong function; the delta cache keyed on session output; projection was unproven. | A cache keys every input of what it keeps, and keeps only a session-independent result. | D6 caches `_additions` before the session filter and `compile_listing` before `known_generation`. It drops the projection cache. A only; S, Q and C use none of these caches. Tests vary each key input and see a rebuild. |
| N4. The memory bound referenced a slot cap that real vaults exceed. | The read model's bytes per vault and per process stay within their caps on every vault. | D8 states the model, counts bytes per structure and caps vault and process. Python holds no full postings. A, S, Q and C fall back on a cap with the same answer. |
| R1. The page ID was the `fts` rowid, which each save replaces. | Within one ID epoch an ID names one path, a save keeps it, and the ID space stays within twice the live pages. | D1 interns paths, tombstones deletes, treats a rename as delete plus add, and compacts in bulk. A: the vector array keys on the matrix and the ID epoch (D4). A, S, Q, C: every bitmap and statistic indexes by ID. A test saves, renames and deletes pages, then compares each lane's leads with today's. |
| R2. The published plan and the bitmaps were two verdict stores. | When the read model serves, its bitmaps are the only verdict store, with one invalidation rule. | D3: the published branch reads the bitmap, and `_published_verdicts` stays empty. S, Q, C: `_request_admitted_paths` serves the key's bitmap. A: the handle reads the same bitmap. A test counts zero published-plan entries and zero candidate walks on each path. |
| R3. A global collection counter re-decided every collection-owned page. | A collection commit re-decides only the pages whose release records name that collection. | D2 reads the moved collections from `txns`, and the writer stays unchanged. D3 indexes pages by named collection; held rows, titles, views and files make a verdict live. A, S, Q, C read the same bitmaps. A test commits to one collection and counts the pages re-decided. |
| R4. Both caches keyed on the whole generation. | A cache entry drops only when an input that it read changes. | D6 keys additions on registry digests and kept version names, and the listing on its recorded inputs and listing position. A only; S, Q and C use neither cache. A test saves an unrelated page and sees both entries serve, then changes each input and sees a rebuild. |
| R5. State keyed on the file-registry checkpoint. | Per-generation state keys on the canonical snapshot identity, and a replica adoption at the same head starts a new generation line. | D2 keys on `store_id` and `instance_id`, which an adoption renews. A, S, Q, C pin the same generation. A test adopts a replica at the same head and sees a bulk load before the read model serves again. |
| R6. Ownership keyed on the ownership generation alone. | Manifest-derived state keys on the declaration revisions, including each manifest hash. | D3 reassigns owners when that tuple changes, and the listing records manifest hashes (D6). A, S, Q, C read the owner column. A test edits one manifest's regions and sees only those regions' pages re-decided. |

## Risks / Trade-offs

- **Item 6 stays here.** The read model leaves the per-path governance costs in place. The governance batch removes them, and D10's `off` arm already carries it, so the bar credits this change with its own gain only.
- **Live verdicts.** A vault where many verdicts read sessions or grants keeps per-request work for those pages. Status reports the undecided share per key.
- **Collection commits.** A commit re-decides the pages whose records name its collection, under every live key. A busy collection therefore costs follower time, and status reports that time per collection.
- **Live collection verdicts.** Held rows, titles, views and files change without a `txns` row, so verdicts that read them stay live. Status reports the live share per key and reason.
- **Compaction under load.** The compaction pass runs in bulk scope, so load can park it. Past the tombstone bound the vault serves today's path, which D10's fallback cap counts.
- **Session callers.** A caller with an authorization session gets no key. If many live callers carry one, the fallback cap fails, and the bar says so.
- **Live admission keys.** Many distinct callers multiply the follower's work per commit. The key LRU caps it, and an evicted key decides once again on its next request.
- **Writes during a request.** A write that commits after a request pins its generation does not reach that request. This matches today's snapshot read.
- **Fallback under bursts.** A write burst can outrun the follower. Each request in the gap keeps today's answer and speed, and D10 caps the share.
- **Score tolerance.** A near-tie within the floor's rounding can order differently from today. Ties order by path, and the parity run gates on zero lead differences.

## Migration Plan

1. Ship the Python read model with the switch at `off`, on a build that carries the governance batch. Run parity until no difference remains.
2. Run the bar with `off` against `python`. Make `python` the default when it passes.
3. Ship the Rust core and the companion. Run the bar with `off` against `native`, and `python` against `native`.
4. Make `native` the default when it passes both.
5. Add the two caches, then run the bar again.

Rollback: set `EVERMATTER_READ_MODEL=off`, or install without the companion.

## Open Questions

None. The owner decided the component, the order and the bar. The governance costs of item 6 belong to the governance batch, which is the bar's baseline.
