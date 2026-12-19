## 1. The Python read model (D1 to D5, D9)

- [ ] 1.1 Add the bounded change journal and its triggers to the context catalogue, installed by its schema-version wipe. Read the moved collections from the `txns` rows after the follower's last `txn_id`, with no change to the collection store's writer.
  - Proof: a test folds one page and reads that page alone from the journal, and a commit to one collection names that collection alone.
- [ ] 1.2 Build `catalogue_read_model` with the page and entry tables, D2's five-value generations, chunked arrays and the immutable swap.
  - Proof: a test reads generation n while the follower publishes n+1 and sees no partial state, and a replica adopted at the same head starts a bulk load.
- [ ] 1.3 Build the path-interned page IDs, tombstones, renames as delete plus add, and the compaction with its half bound.
  - Proof: a test saves, renames, deletes and restores pages, keeps each saved page's ID, and compacts at a quarter without a lead difference.
- [ ] 1.4 Build the follower outside bulk scope. It wakes on a commit or a newer position, and reloads in bulk on a gap.
  - Proof: a test writes one page and sees the next generation built from that page and its dependants alone.
- [ ] 1.5 Build the bulk load on one pinned snapshot per catalogue, and report its duration in status.
  - Proof: a request during the load serves from today's path with today's answer.
- [ ] 1.6 Build the key components of D3's table, including the marker-owned filter's admission. First count, in the private evidence, the live requests whose leg carries an authorization session.
  - Proof: tests activate, search, ask and carry as the owner and as a cut reader, and count zero unkeyed fallbacks.
- [ ] 1.6b Gate task 1.7 on the held-membership probe. On a served collection store, decide the owner's collection-owned pages inside `tracks_release` and count their release records by contributor kind. Build task 1.7 as drafted while held rows make only a minority of owned pages live and no title, view or file records appear. If held rows make most owned pages live, revalidate them with `holds_current` on each wake instead.
  - Proof: the private evidence repeats the probe on the build's base, with owned pages per contributor kind and the share that class 4 makes live.
- [ ] 1.7 Build the verdict bitmaps and the four verdict classes, with the class and the release record's collections stored per page. Decide collection-held verdicts inside `tracks_release`; a decision that records nothing is live. Release records come from two threads: the deciding thread writes the collection records before its store request, and the collection-store thread writes the held records. Carry one witness across both. The deciding thread opens the witness, passes its handle with the store request, and the collection-store thread records into that same witness. The decision does not move into the store request, because that would queue governance work behind store turns. `SnapshotHandle.tracks_release` raises off the snapshot's owner thread, so the shared witness registers through `_RELEASE_READERS` for each thread's connection, scoped to the one request that the collection-store thread serves. A test decides a page whose verdict depends on a held row and checks that the witness holds both the collection record and the held record. It then changes the hold without a `txns` row and checks that the verdict is live, not stale.
  - Proof: a randomized test compares each bitmap with today's `_admits` and `_released` after page, container-parent, collection, held-row and ref-page writes, and a commit to one collection re-decides only its pages.
- [ ] 1.8 Make the bitmaps the published plan's storage, and keep `_published_verdicts` and `_page_signature_maps` empty while the read model serves.
  - Proof: search, ask_memory and carry at a held generation record zero published-plan entries and zero candidate walks.
- [ ] 1.9 Invalidate keys on policy, grant, registry and alias changes, and cap live keys with an LRU bound. Key owner assignment on the declaration revisions.
  - Proof: a policy change between two requests makes the second decide every page once, and a manifest edit re-decides only its old and new regions.
- [ ] 1.10 Return the `AdmittedSet` handle from `_task_entries`, and route the text, method, vector and routing lanes to it. Key the vector page-ID array on the matrix identity and the ID epoch.
  - Proof: on a second activation at one generation, counters of Python verdict calls and entries built read zero for unchanged pages, and a save before the next activation keeps the dense lane's leads equal to today's.
- [ ] 1.11 Route `_request_admitted_paths` and the admitted rung's statistics to the key, for search, ask_memory and carry.
  - Proof: a second request at one generation shows no statistics build on each path.
- [ ] 1.12 Build the incremental statistics, the frequency histogram and the `math.fsum` floor.
  - Proof: a commit of one page touches only its terms, and every score stays within D5's tolerance of today's.
- [ ] 1.13 Add `EVERMATTER_READ_MODEL` with `off`, `python`, `native` and `parity`, the fallbacks by reason and the status fields.
  - Proof: a test for each fallback reason serves today's answer and counts the reason in status.
- [ ] 1.14 Run the admitted-ranking, withheld-page, carry, title, method-unit and link tests with the switch `off` and `python`.
  - Proof: `tests/test_admitted_ranking_equivalence.py` and the activation tests pass on both values, with D5's tolerance on scores.
- [ ] 1.15 Run parity over the test corpus, the turn set and the query set, and fix every difference.
  - Proof: the parity record holds no difference after the run.
- [ ] 1.16 Run D10's bar with `off` against `python` on a build that carries the governance batch, and record the verdict per condition here, without numbers.
  - Proof: the owner's private evidence holds the run files, and this task names each condition with pass or fail.

## 2. The Rust core (D5, D8)

- [ ] 2.1 Create the crate `native/catalogue-read-model` as a PyO3 `abi3-py311` module in the companion distribution.
  - Proof: `uv sync --frozen` without the extra runs with no Rust toolchain, and the main wheel stays pure.
- [ ] 2.2 Add a build check that fails when the companion links a SQLite library.
  - Proof: the check fails on a test build that links rusqlite, and passes on the crate.
- [ ] 2.3 Build the tables, roaring bitmaps, statistics, postings and adjacency behind the Python read model's interface, with the immutable swap.
  - Proof: the Python read model's tests pass against the core.
- [ ] 2.4 Build the Okapi figures per generation and key, and the admitted rung, carry, title, unit and link calls.
  - Proof: a randomized test equals the Python read model's candidates exactly and its scores within D5's tolerance, before and after a write.
- [ ] 2.5 Release the GIL for each whole call.
  - Proof: a test runs a call beside a busy Python thread and observes that thread progress during the call.
- [ ] 2.6 Count bytes per structure, add both caps, set their defaults from the memory model, and drop the replaced Python caches.
  - Proof: a test fills two vaults past the process cap, sees the older one evicted with its reason, and reads today's answer.
- [ ] 2.7 Build companion wheels per platform without failing the release on a missing one, and report a missing wheel in status.
  - Proof: a release rehearsal without one platform's wheel publishes, and that platform reports the Python read model.
- [ ] 2.8 Run D10's bar with `off` against `native`, and with `python` against `native`, and record the verdicts here.
  - Proof: the owner's private evidence holds the run files, and this task names each condition with pass or fail.

## 3. The caches and the second consumer (D6, D7)

- [ ] 3.1 Cache `vocabulary_delta._additions` before the session filter, keyed and validated as D6 states.
  - Proof: two sessions share one history read across an unrelated save, each gets the rows that today's path gives it, and a registry save rebuilds.
- [ ] 3.2 Cache `skills_context.compile_listing` before `known_generation`, keyed on its recorded inputs and the listing position as D6 states.
  - Proof: a second turn after an unrelated save decides no unit, and a change to each recorded input rebuilds the listing.
- [ ] 3.3 Move the activation index's incremental update onto the follower's changed paths.
  - Proof: a save updates the activation index from the follower with no whole stored-catalogue read.
- [ ] 3.4 Run D10's bar with the caches on, and record the verdict here.
  - Proof: the owner's private evidence holds the run files, and this task names each condition with pass or fail.

## 4. Closure

- [ ] 4.1 Make each value the default that its bar passed, and record any failed bar with the spans that held the time.
  - Proof: the release notes or this task state the outcome.
- [ ] 4.2 Synchronize the delta specs and archive this change with `openspec archive` once it ships.
  - Proof: the strict gate passes before and after the archive.
