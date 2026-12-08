## Why

Governance hands each reader a Python function, not data. A reader takes `keep: Callable[[str], bool]` or `visible: Callable[[str], bool]`, and `src` holds about 40 and about 110 such parameters. SQL cannot call a Python function, so each reader reads its rows first and filters them afterwards.

Each reader then answers the same questions alone:

- Does the filter run before or after `LIMIT`?
- Which edge ends and authoring pages does it check?
- How does it count?
- What does a budget cut reveal?
- What does it cache?

The answers differ, and some differences are disclosure risks:

- A connections read that its budget stops serves fewer mentions with no mark. A caller can infer a lower bound on the withheld mentions that sort before the last one served.
- `neighbors_for` reads every edge of each seed with no `LIMIT`, then filters in Python.
- Each verdict cache invalidates in its own way: the process memo of scope sets, the published verdicts of the lexical catalogue, the homonym cache of the graph view and the per-request memos.

Three causes sit under this:

1. **Membership is not stored.** Scope membership evaluates the live policy at read time. The cost sits in process memory, in caches that each invalidate in their own way.
2. **Links store the owner's resolution.** A restricted reader re-resolves each link whose candidates mix released and withheld pages. Filtering edges that were resolved over the whole vault is not the same as resolving them in the filtered vault.
3. **File mode doubles the paths.** The restricted code forks on the vault mode about 20 times across `egress`, `epistemic_graph`, `vault` and `working_set`.

The single store already removes the file-system cost: `make-vault-store-canonical` decides a stored page by its scope set, with no stat and no parse. This change lets converted readers join governed rows for visibility. Link re-resolution keeps the existing resolver where ranked rows fail equivalence.

## What Changes

- **Stored scope set.** A new derived table records each stored page's scope set and the facts that prove it current: hash, epoch, parent hash and sensitivity generation. The derivation computes it with the unchanged membership evaluation. `page_admission` does not change.
- **One stale route, named exceptions, otherwise absent.** A simple page (`page_admission.simple = 1`) whose row fails only its epoch is evaluated from its stored subject, as D13 does. The per-path chain decides bridges, session and RAW grants, container children, collection layers, any other page whose facts are not simple and failed intents. A non-Markdown artifact is decided only when a caller names it. A named exception's level replaces any row level. Any other page without a current row is absent for a filtering caller until the store derives it, and no governed view releases it.
- **Admitted views.** A request builds a set of disclosure levels for each caller and declared purpose it uses, one for each distinct scope set, plus the named exceptions, and the parsed access configuration that recall exclusion reads. A blocked policy or an unresolved principal yields no rows, and an unbound connection raises an error. Recall exclusion is not stored. No caller state outlives the request.
- **Governed SQL views.** Each store read connection gets views that join each row's scope set with those levels. The views filter rows and expose no body text. One view exposes one line: `released_inbound` shows a link's source line only where the source page is released at the excerpt level, as the inbound list does today. It exposes `raw_target` under the same rule. The inbound list keeps its reader-side target gate, and a reader of the view applies that gate first. A reader that reads them filters before `LIMIT`, `COUNT` and recursion.
- **Link resolution.** The graph readers keep homonym-group re-resolution. A rank join to `released_pages` loses a valid root-path candidate in the general resolver. Graph rank equivalence still needs proof within the graph’s corpus.
- **Honest-mistake guard.** A SQLite authorizer checks that protected reads use a governed or trusted view. It guards the vault store file against mistakes in this repository. A CI schema-walk check fails when a store table has no entry in its registry. CI runs the authorizer in record mode first. Production denies direct reads one table family at a time after the last reader converts.
- **One rule.** In store mode, a restricted read returns what the same read returns on the vault without the caller's withheld pages. The design names the differences from today's behaviour, the four kept exceptions and the listing exception, and the spec states them.
- **Ranking from the view.** A restricted `find` takes its ranking statistics from the pages its view names (D8), so withheld pages no longer shape search order. FTS5 `bm25()` never ranks a filtering caller.
- **Deletions.** In store mode, the per-path admission loop and published verdicts go as their reader families convert. The graph keeps its homonym re-resolution. D13's memo serves the stale route.
- **Store-only features.** New graph and curation features build on the views and ship for store-mode vaults only. The owner decided this on 2026-11-30.

The change adds no vocabulary in code. A level, a threshold and a flag come from the governance kernel's constants and from closed attributes that a registry schema declares.

The change claims no latency gain and does not close tasks 3.2 or 3.6 of `make-vault-store-canonical`. It keeps the declared store-load budgets.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `canonical-vault-store`: a stored page has a scope-set row under a currency proof, one stale route with named exceptions, governed views over an admitted view bound to each connection, a staged authorizer, and limits and cuts that depend on no withheld row. This spec exists only as a delta of the unarchived change `make-vault-store-canonical`, so this change adds requirements and does not modify one. Those requirements moved into the `canonical-vault-store` delta of `make-vault-store-canonical`, which creates that capability whole when it archives.
- `governance-kernel`: the requirement "Query-time scope membership" allows a derived scope set in store mode under an epoch. Unresolved membership is never stored as empty, and a blocked policy writes no row. A conflicted policy writes rows. New requirements state that a restricted read equals the vault without the withheld pages, and that no caller verdict is stored.

- `epistemic-graph`: a MODIFIED copy of the requirement "Derived Epistemic Graph Sidecar" carries the scenario "Restricted store reads retain scalar admission parity", amended. A stored scope set under its currency proof and the per-view link resolution now count as ways to meet it, and a part, frame or inheriting page without a current row is withheld. The copy is long, so it carries a strict-gate baseline key, as "Query-time scope membership" does.

- `video-scene-frames`: a MODIFIED copy of the requirement "Find Groups Frames Under the Parent Video" adds one exception. For a filtering caller in store mode, a withheld frame lends its parent video no match.

Its `canonical-vault-store` requirements ride the delta of `make-vault-store-canonical`, which creates that capability, and its `epistemic-graph` amendment is carried in that change's refreshed MODIFIED block.

## Impact

- **Relation to `make-vault-store-canonical`.** This change replaces D13's read-time membership with a stored scope set and a stored epoch. D13's memo stays, as the engine of the stale route. It reverses one sentence of D13: a policy-document edit then starts a background pass. It does not close tasks 3.2 or 3.6.
- **Relation to `add-graph-traversal-queries`.** That change compiles recursive queries over `released_nodes` and `released_edges` and assumes them. This change supplies them as governed views. Evidence obligations of a path stay with the traversal change.
- **Relation to the sensitivity change.** A separate change in flight on its own branch derives each page's effective sensitivity through its citations and lets a scope select by it. Its derivation publication re-derives the scope-set row of each page whose effective value it publishes, in the same transaction. Its facts that name no path then come from the governed views instead of separate checks. The two changes share the scope-set row and change different requirements. The later one rebases onto the earlier.
- **Relation to the entity-mention change.** A separate change in flight on its own branch stores link candidates for name links and keeps vault-wide ambiguity for mentions. Batch 3 of this change checks whether those rows can serve as its link candidates. Mention ambiguity stays an exception to "as if absent".
- **Code.** `governance/page_admission.py`, `vault_store/derive.py`, `vault_store/read.py`, the read connection opener in `collection_store/connection.py`, `governance/egress.py`, `epistemic_graph.py`, `vault.py`, `lexstore.py` and `published_admission.py`.
- **Stored data.** Three new derived tables. `FACTS_VERSION` does not change. Migration, verification and rollback follow D13's path. A git revert leaves an ignored table.
- **Users.** A restricted caller can see six differences. `find` returns more visible hits. In store mode, a page that the caller may see and that matched a search only through the text of a withheld child no longer ranks, such as a video whose only match is its withheld scene frame: the answer equals the one with the withheld pages deleted, and it no longer leaks that the child matched. This follows from the rule "withheld pages are absent", which the owner decided on 2026-11-30. A read that a deadline cuts refuses and says to retry or narrow. A page whose derivation is pending stays absent until derived. After a release upgrade, an edit to a scopes, rules or grants document, or a source edit, inheriting pages stay absent until the scope-set pass re-derives them. Under a policy with a sensitivity selector, a release upgrade or a policy-document edit makes every page absent for filtering callers until the pass completes, and a page derived while the policy was blocked stays absent after recovery until the pass derives it. A page whose access cannot be resolved for a moment stays absent for a filtering caller for up to ten minutes, where today the per-path chain recovers on the next request. An unfenced owner sees none. A fenced owner is a filtering caller and sees the same effects.
- **Operations.** Each release re-derives the scope sets once, in the background, because the epoch carries the release version.
- **Delivery.** Five batches, in the order of `tasks.md`.
