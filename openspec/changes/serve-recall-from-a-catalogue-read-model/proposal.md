## Why

Recall slows down under concurrent load. Each request stage pays for its waits on the interpreter lock. So every Python step that leaves the request thread also removes its waits.

The request path repeats catalogue work in five places:
- `working_set._task_entries` reads every context-catalogue row on every request, builds an entry for each and tests each against the release filter.
- The owner's release filter has no identity, so `LexicalStore._request_admitted_paths` decides every collection-owned page per request. No published verdict ever serves the owner.
- Lexical ranking walks the admitted set, builds postings and counts document frequencies per request.
- The vocabulary delta reads and admits every registry's history on every call, although that work does not depend on the session.
- The skills listing decides the release of every candidate on every turn.

All these inputs change only when the catalogue, the policy or the registries change. This change moves that work into one component that updates per commit, not per request.

The profile also found per-path governance work outside the catalogue: policy reloads, per-read connections, manifest discovery and per-lead release checks. The governance batch owns that work, and this change measures its gain on top of that batch.

## What Changes

- **A catalogue read model.** One component holds, per generation, the page and entry tables, admission verdicts as bitmaps, ranking statistics, postings and link adjacency. Requests read it; no request walks the catalogue. Each page keeps one interned ID across saves, and a bounded compaction removes deleted IDs.
- **One follower.** One follower thread reads the two catalogue journals, the store's audit log and the collection store's `txns` rows after each commit, at request priority. It builds the next generation from the changed pages, their dependants and the pages of the collections that moved. It publishes by an immutable swap, and a request pins one generation for its whole life. A generation keys on the store's canonical identity, so adopting a replica starts a new one.
- **A key for every leg.** Each admission leg shape gets a key component, including store cuts and the owner's marker-owned filter. The bitmaps become the published plan's only verdict store. Verdicts fall in four classes, and the class names what the follower re-decides. Verdicts that read a session, a grant or collection state outside the `txns` log stay per request.
- **An admitted-set handle.** Activation passes a handle with the key, not a set. Lanes test membership in it, and only leads become entries.
- **A postings engine.** It ranks admitted callers on the bitmaps. The follower updates its statistics per changed term, and the idf floor uses an exact sum over a frequency histogram. The rungs that rank with FTS5 `bm25()` keep their MATCH.
- **Two keyed caches.** The vocabulary additions and the skills listing keep their session-independent result per key. Each entry drops only when an input that it read changes, so an unrelated save keeps it. The released projection gets no cache.
- **A second consumer.** The activation index takes its changed paths from the same follower. Its Python incremental update ships first, in a separate batch.
- **A Rust core.** The read model's state moves into a PyO3 `abi3-py311` module in the optional companion distribution. Each call releases the GIL whole. The Python caches it replaces are dropped when the module is present.
- **A memory bound.** The read model counts its own bytes. One cap bounds each vault and one bounds the process, so a hosted cell stays bounded however many vaults it serves.
- **Fallback.** A missing module serves from the Python read model. A file-mode vault, a generation mismatch, an engine error, an unkeyed leg, a cap or the tombstone bound serves from today's Python path, with identical verdicts. Status counts each fallback.
- **The bar.** Two activation lanes, a search lane, an ask_memory lane and a live-like writer run at once, on a build that already carries the governance batch. Activation wall time must fall. Search and ask_memory must not slow down, and their lexical stage must speed up. Parity must show zero differences.
- **Wheels never block a release.** A platform without a companion wheel installs the pure distribution, and status reports it.

Not in this change: governance and admission rules, the per-path governance costs named above, file-mode vaults, the tokenizer, the encoder and numpy, any ranking formula, and the link graph's compile. The garbage-collector freeze and the activation index's incremental update ship in the earlier batch.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `find-recall-efficiency`: recall reads a per-generation catalogue read model with a follower, keyed verdict bitmaps, a postings engine, keyed caches, a memory bound, a fallback, a switch and an outcome bar.
- `context-activation`: activation selects task entries through an admitted-set handle and serves the same packet whichever path serves it.
- `software-release`: the optional companion carries the read model's Rust core, and a missing platform wheel never fails a release.

## Impact

- **Code.** A new module `catalogue_read_model.py` holds the generations, the follower and the Python read model. A new crate `native/catalogue-read-model` holds the Rust core. `working_set._task_entries`, `task_candidates`, `LexicalStore._bm25_query`, `carry_term_statistics`, `title_contact_paths_result`, the method-unit search, the vector lane and `read_connections` read it. `LexicalStore._request_admitted_paths` reads the bitmaps in place of its published verdicts. `egress.release_walk_filter` gives the marker-owned filter an admission. The context catalogue gains a change journal. The collection store's writer stays unchanged: the follower reads its `txns` rows. `vocabulary_delta` and `skills_context` gain keyed caches. `find.cache_status` reports the read model.
- **Tests.** A parity suite runs each recall path with the switch off and on. The existing admitted-ranking and withheld-page tests run on every engine.
- **Build and CI.** maturin builds the companion. Only pull requests that change `native/` build Rust.
- **Operations.** Status reports the generation, bytes per vault and process, fallbacks and evictions by reason, and the companion's presence.
- **Related changes.** `move-store-hot-paths-to-rust` owns D1 and D5, which this change follows.
