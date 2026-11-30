## Context

`make-vault-store-canonical` made the single store the source of truth for pages. D13 of that change decides a stored page by its scope set, with no stat and no parse. So the file system is no longer the cost. Four problems remain.

1. **Governance hands each reader a function.** A reader takes `keep: Callable[[str], bool]` or `visible: Callable[[str], bool]`. `src` holds about 40 and about 110 such parameters. Some readers also get a batch route on the side (`Admission` in `src/exomem/published_admission.py:18`). So each reader filters after it reads, and decides alone where to filter, how to count, what a cut reveals and what to cache.
2. **Membership is not stored, so SQL has nothing to join on.** Membership evaluates the live policy at read time (`src/exomem/governance/membership.py:7`). The cost sits in process memory: D13's memo of scope sets (`src/exomem/governance/page_admission.py:141`) and several verdict caches that each invalidate differently.
3. **Link rows hold the owner's resolution.** A restricted reader re-resolves each link whose candidates mix released and withheld pages (`GraphView.target_changes` at `src/exomem/epistemic_graph.py:17555`, `GraphView._withheld_name_keys` at `epistemic_graph.py:17800`, `_homonym_paths` at `epistemic_graph.py:16511`).
4. **File-mode parity doubles every path.** The restricted code forks on the vault mode about 20 times across `egress`, `epistemic_graph`, `vault` and `working_set`.

The code already states the rule that this change makes structural. A derived structure "decides its candidates before it counts, ranks or emits them, so what it returns reads as if the withheld pages were absent" (`restricted_release_filter` at `src/exomem/governance/egress.py:9011`).

The worth of the change is correctness by construction, the end of per-reader filtering, and the end of file-mode parity for new work. It is not a latency change. The change keeps the declared store-load budgets and claims no speed-up.

## Goals / Non-Goals

**Goals**
- One admitted relation for each request. A converted reader filters in SQL before `LIMIT`, `COUNT` and recursion.
- Decisions for each request grow with the number of distinct scope sets, not with the number of pages.
- One membership kernel. The store holds its output.
- Links resolve for each caller's view, in SQL.
- A reader that reads a protected table outside a governed view fails CI. In production it fails closed once its table family is fully converted.
- Every declared store-load budget stays met.

**Non-Goals**
- No change to a disclosure threshold, the policy language, the release kernel, the connector ceiling or the audit record.
- No stored caller verdict.
- No change to file mode. It keeps its function route, frozen, until D15 step 2 retires it.
- Records rows stay on `RowFilter`.
- No defence against in-process code that bypasses the governed views on purpose.
- No fix for timing channels.
- No latency claim. The change does not close tasks 3.2 or 3.6 of `make-vault-store-canonical`.
- No vocabulary in code (registry rule C4). The change reads levels, flags and closed attributes that a registry schema declares, and it branches on no entry key.

## Decisions

### D1. The scope set lives in its own derived table

Three new tables:

- `page_scope_set(path PRIMARY KEY, sha256, epoch, state, scope_set_id, inherit_path, inherit_sha256, sensitivity_generation, recall_excluded)`;
- `scope_set(scope_set_id, scope_ids UNIQUE)`;
- `scope_set_queue(path PRIMARY KEY)` for pages that wait for the scope-set pass.

`inherit_path` carries an index. `state` is `resolved` or `unresolved`. An unresolved membership is never stored as an empty scope set.

This is a new owner object. `page_admission` and `FACTS_VERSION` do not change. An older build treats a newer owner version as current (`_owners_behind` at `src/exomem/vault_store/rederive.py:247`) and never reads the table. So a git revert leaves an ignored table, and D13's facts keep serving. Store-mode rollback drops the table through `store_mode_objects` (`src/exomem/collection_store/schema.py`).

The derivation writes the row where it writes the admission facts (`page_admission.replace_row` at `src/exomem/vault_store/derive.py:579`), through the unchanged membership kernel. It derives a plain page's row through `evaluate_subject` and a part's or frame's row through `evaluate_snapshot` (`src/exomem/governance/membership.py:909`), which reads the parent live. A part takes the parent's scopes. A frame takes the parent's scopes and its own. It writes no row under a blocked policy. A conflicted policy serves its last good compile with an unchanged fingerprint (`src/exomem/governance/policy.py:380`, `policy.py:1288`), so the derivation writes rows under it. A blocked policy compiles with empty scopes (`_blocked` at `src/exomem/governance/policy.py:965`), and an empty policy evaluates to the empty set (`src/exomem/governance/membership.py:317`).

The derivation writes a row for a plain page, and for a single-level part or frame. Three kinds of page get no row: a container child, a child whose parent itself inherits (`src/exomem/governance/membership.py:703`), and any other page whose facts are not simple. The named exceptions decide them (D4).

A parent's derivation adds its children's paths to `scope_set_queue` in its own transaction. Their rows fail check 3 of D3 until the scope-set pass drains the queue. The derivation queues no intent for them, so the derivation backlog does not grow. The derivation publication of the sensitivity change adds the scope children of each page whose effective classes it publishes to the same queue, in the same transaction. Together these cover a parent whose class changes with no byte change.

### D2. The epoch

The epoch is a digest of only the inputs of a stored scope set:

- the release version;
- a scope-set version;
- `FACTS_VERSION`;
- `membership.subject_inputs`;
- a digest of the recall-exclusion inputs: the access file's excluded tier, and whether the access file is in its fail-closed state (`_excluded_under` at `src/exomem/access.py:340`). The stored `recall_excluded` flag depends on both. Recovery from the fail-closed state therefore moves the epoch, and the pass rewrites the flags.

`membership.subject_inputs` (`membership.py:330`) digests the vault root, the compiled policy's fingerprint, the managed-root folder name and a digest of the connector requirement. The fingerprint hashes every scopes, rules and grants document of the policy (`_content_fingerprint` at `src/exomem/governance/policy.py:1226`). So `subject_inputs` already covers the scope definitions (`policy.scopes`, `residual_scope_id`), and an edit to any of those three document kinds, a policy-document edit, moves the epoch. No separate scope-definition digest is added. A session grant, the purpose and audience that a caller presents, and a tombstone are not in the epoch: the admitted view applies them for each request, and they touch no stored row. The organisation cap is a rule of kind `org_cap` (`policy.py:190`, `policy.py:302`), so it moves the fingerprint like any other rule.

The release version makes every upgrade re-derive. So a change to the evaluation code cannot leave a stale stored scope set. An example is the case-insensitive path selectors of the sensitivity change (its D8).

The store thread runs the pass in bounded batches, as a scheduler tick. The warm-up does not wait for it. The pass runs once for each epoch, with a watermark, as the owner pass records its `PASS` (`rederive.py:310`). It covers every page that has no current resolved row: a page in `scope_set_queue`, a page with no row, a page with an `unresolved` row and a page with an old epoch. A page that gets no row by design is recorded as visited in that pass, and the pass does not visit it again until the epoch moves or the page changes. The pass retries an `unresolved` row on a doubling delay that stops at ten minutes. A queue entry for the page, or an epoch move, resets the delay to zero. The page stays absent meanwhile. The cap bounds how long a transient failure hides a page, and a page that stays unresolved costs at most six evaluations an hour. So a page derived under a blocked policy, a transient `unresolved` row and a child derived before its parent are all retried, and none waits for an edit. The pass re-derives queued children first, then rows that inherit, then plain rows. A registry pass moves the epoch only when it changes `subject_inputs`.

This reverses a sentence of D13 and of `membership.py`: "a policy edit needs no rebuild". A policy-document edit now starts a background pass. Reads stay correct while the pass runs: a simple page takes the stale route, and any other page without a current row is absent until the pass reaches it (D4).

### D3. The currency proof

A row answers only while all five hold:

1. Its path and `sha256` match `store_pages` at the request's snapshot.
2. Its epoch equals the request's epoch.
3. Its `inherit_sha256` matches the parent's current hash.
4. Under a policy with a sensitivity selector, its `sensitivity_generation` equals the page's published generation. The page is also outside the pending lineage set that the sensitivity change defines (its D5).
5. Its path is not in `scope_set_queue`.

A row that fails check 3, 4 or 5 never takes the stale route.

The derivation publication of the sensitivity change re-derives the row of each page whose `effective` value it publishes, and queues its scope children, in that same transaction. The commit does not. A proof that only compared `sha256` would miss a source's change of class, which the page's own hash does not move (its D3, "Rejected: inheritance in `page_admission`").

### D4. One stale route, named exceptions, otherwise absent

**Stale route.** It applies only to a simple page (`page_admission.simple = 1`, `src/exomem/governance/page_admission.py:39`) whose admission facts are current at the snapshot and whose row fails only the epoch check, under a policy with no sensitivity selector. A SQL function evaluates the stored subject through `evaluate_subject` and memoizes the scope set in D13's map (`page_admission.py:141`). When the admitted view holds no level for that scope set, the function decides it and adds it to the view. The function takes the policy and header from the bound admitted view, never from `read.request_memo`. When a converted reader filters on the stored `recall_excluded` flag, the stale route recomputes the flag with `_excluded_under` (`src/exomem/access.py:340`), from the access configuration that the admitted view holds. That function is pure, so the route still reads no page and runs no SQL. In a version-1 vault with legacy registry storage, its registry lookup can stat registry files (`_legacy_storage` at `src/exomem/vocabulary/instances.py:262`). The admitted view memoizes that lookup for the request.

**Named exceptions.** `_decide_path` decides these before the request's first governed statement, and `_DECISION_MEMO` (`egress.py:1858`) memoizes them:

- bridges;
- paths that an active session grant names (`active_session_grants` at `src/exomem/governance/authorization_session_authority.py:717`);
- RAW-marked paths for a caller with RAW authority, or with a release grant that names the path for this audience, surface, issuer and purpose (`permits` at `src/exomem/governance/raw_protection.py:183`). A RAW-marked page is absent for any other non-owner;
- container children, collection layers, payload trees, frontmatter disagreements and multi-level inheritance;
- any other page whose facts are not simple;
- failed intents, decided from their bytes.

**Absent.** A filtering caller does not see a page without an answering row in three cases, until the store derives its row:

- a page with a pending derivation intent;
- a page in the pending lineage set, or any page whose proof fails under a policy with a sensitivity selector;
- a part, frame or inheriting page whose row fails its proof.

Absence depends only on the page's own state. The request door already waits up to one second for pending intents (D2 of `make-vault-store-canonical`).

**Measurement gate.** Batch 1 measures the count of named exceptions on the drill vault and on a copy of a real vault, counting container children and payload-tree pages as well as collection layers. If the count is large, two remedies come before any reader converts:

- Collection views get a scope set from collection governance metadata, in the shape of `RowFilter` (`src/exomem/collection_store/governance.py:329`).
- Container children get a stored row, derived through `evaluate_snapshot`, with the parent-hash check of D3 and the queue rules of D1. The release rule comes with it: a stored row admits the child only while, for this caller, its parent is at `LEVEL_FULL` and the parent's sidecar decision is full (`container_parent_allows` at `egress.py:2408`, the check at `egress.py:2435`). The governed views express this as a join on the parent's level in the admitted view. Until the remedy lands, container children stay named exceptions.

Batch 1 also measures the absence window after a release upgrade at the load target: the time until the watermark of the pass covers every page. The epoch keeps the release version. If that window is too long, the owner decides, with the measurement in hand (open question 3). The change does not switch the epoch silently.

### D5. The admitted view

The request builds the admitted view once and holds it on the request scope (`_RequestScope` in `src/exomem/vault_store/read.py:775`). It holds:

- **Filtering.** Whether `restricted_release_filter` returns a filter (`egress.py:9011`). That covers a fenced owner, RAW authority and a bound writer's collection views. For an unfiltered caller, the scope-set predicate is switched off once for each statement. Tombstones still apply.
- **Blocked.** The policy is blocked (`policy.blocked`), the principal is unresolved, or the connector boundary is unavailable. A blocked filtering caller gets no rows from any governed view, because each egress site refuses first today (`egress.py:1240`, `egress.py:3548`).
- A level for each scope set: `decide` once, with the connector's `permits_scopes`, the audience, the purpose, the standing grants and the organisation cap.
- The named exceptions with their levels, the tombstone list and the sensitivity flag.

One helper binds the admitted view wherever a request scope is installed: `request_snapshot`, `records_page_snapshot` (`read.py:803`) and `pinned`. `snapshot()` (`read.py:932`) binds the admitted view to every connection that it opens for the request, including the connections of inherited-context workers. It unbinds the view on release. A connection with no binding gets no rows from a governed view.

A background builder binds an explicit system view. What it builds is caller-independent, and the path that serves it must still filter.

### D6. Governed views filter rows, not content

The store creates the TEMP views when a connection opens, before `PRAGMA query_only=ON` (`src/exomem/collection_store/connection.py:802`). A probe on a stock SQLite shows that `query_only` refuses DDL afterwards. Batch 2 repeats the probe on the bundled SQLite.

- Inner views with a per-connection random name do the base reads. The public names wrap them.
- Predicates read the bound admitted view through SQL functions inside uncorrelated subqueries. In the probe, SQLite runs these once for each statement. Batch 2 confirms it.
- `released_pages` and `full_pages` expose identity and metadata columns. `named_pages` and `notice_pages` expose `path` and `level` only, because a notice carries no path, title or metadata (`_notice` at `egress.py:1574`). No view exposes body or excerpt text. Content stays with today's per-page presentation (`annotate_hits`, `read_memory`), which receives the level.

| View | Level | For |
|---|---|---|
| `named_pages` | 1 and up | identity resolution (`_visible_candidates` at `egress.py:2859`, test at `egress.py:2898`) |
| `released_pages` | `RELEASE_FLOOR` and up | lists, graph, links, counts |
| `full_pages` | `LEVEL_FULL` | dataset values and history |
| `notice_pages` | 1 to 4 | notices that `find` shows in spare slots |

Built on these:

- `released_links` (D7).
- `released_edges`: both ends and the authoring page must be released, and targets come from `released_links`.
- `released_nodes`, `released_units` and `released_inbound`.

Every page-bearing derived table maps to a view:

- `graph_dependencies` folds into `released_links`. `inbound_sources` folds into `released_inbound`, which keeps the inbound scan rule: a link counts by its path forms, or by its stem when the stem is unique among released pages (`_select_inbound_wikilinks` at `vault.py:10239`). A title link or a prior-path link does not count as inbound.
- `graph_parent_refs` folds into `released_units`.
- `graph_unit_links` folds into `released_edges`.
- `graph_meta` holds no page and stays unprotected.

### D7. Link candidates resolve for each view, before the graph readers convert

Store `link_candidate(name_key, candidate_path, axis_rank)`, keyed by the link's name key. Source pages reach name keys through `graph_dependencies`. So a new homonym adds one row and does not touch every page that links the name.

For each view, the released candidates with the lowest rank win:

- one winner: the link is resolved;
- several winners: the link is ambiguous;
- none: the link is unresolved. A reader that reads placeholders gets a placeholder. A reader that drops them gets nothing.

This must equal `_normalize_wikilink` with `visible` (`src/exomem/vault.py:11054`). The proof runs first, on the homonym cases of task 3.5 of `make-vault-store-canonical`. Until then the equivalence is unverified.

Name mentions keep vault-wide ambiguity. The entity-mention change accepted that disclosure. It is not a consequence of this rule.

### D8. Ranking keeps admitted statistics

A restricted `find` takes its admission from `named_pages`. The BM25 statistics stay with `_admitted_corpus_statistics` (`src/exomem/lexstore.py:12898`), keyed by the admitted relation's content and the generation, never by the caller.

FTS5 `bm25()` never ranks a filtering caller. It uses whole-corpus statistics, which would open a document-frequency channel that today's code closes.

### D9. The authorizer is an honest-mistake guard, introduced in stages

The authorizer guards against honest mistakes by code in this repository. It is not a security boundary.

**Static rules** apply to every plain request reader, the owner's included:

- Allow SELECT, READ, FUNCTION, RECURSIVE, TRANSACTION and a closed list of read-only PRAGMAs. FTS5 issues `data_version`. Deny every other action. A probe on a stock SQLite shows PRAGMA writes, DDL and ATTACH refused.
- Allow a read of a protected table only when the innermost view is one of the connection's random-named inner views. In the probe, a CTE named like a public view is refused, while recursive walks and counts over governed views work.
- The rules never depend on the request, because SQLite authorizes at prepare time. A cached statement therefore stays valid across requests.

Batch 2 repeats each probe on the bundled SQLite. The existing action whitelist of `_head_only` (`connection.py:692`) is the pattern.

**Trusted access.** Governance kernel reads and background builders use trusted system views. Only the governance module hands out their names.

**What is protected.** `store_pages` and `page_admission` from batch 2. The page-bearing graph and inbound tables and `page_scope_set` from batch 4. The lexical page rows and `semantic_units` from batch 5. Not protected: the FTS tables, because FTS5's own shadow reads look exactly like direct reads in the probe, and `graph_meta`.

**The `StoreSnapshot` methods split by use** (`read.py:210`):

- Existence and integrity checks read a trusted view. They are `children()` for the write-path collision and spelling check (`read.py:252`; `vault.py:1105`, `vault.py:8131`; `path_variants.py:103`) and `page_paths()` for store-or-disk routing (`read.py:1335`) and the inbound walk (`targets.py:119`). They return no page content to a caller. The write-path checks keep one existence signal on purpose (see Deliberate differences).
- Listings that return pages to a caller (`pages`, `index_folder_counts`) read governed views.
- `page_bodies_before` stays on a trusted view. Its callers present each page through per-page presentation.

The byte chokepoint reads one named path through a trusted view.

**Rollout.**

1. CI runs the authorizer in record mode over the registered-read run, from batch 2. Any protected read outside a governed view fails the build.
2. Production denies a table family once its last reader has converted.

The authorizer does not stop deliberate bypass by in-process code.

### D10. Limits and cuts

A row limit counts released rows only, because it applies after the join. When a time deadline cuts a filtering caller's read, the read refuses with a retry outcome. It does not serve a partial result. So the served content never depends on withheld rows. The refusal tells the caller to retry once and, if it refuses again, to narrow the read with a lower `limit`, `depth` or `max_nodes`. Whether a deadline cuts a read can depend on how many rows the read scans, withheld rows included. That is a coarse channel, like timing, and this change does not close it.

### D11. The backstop stays scalar

The terminal postfilter keeps `_decide_path` for each path that a result names. Its cost is bounded by the result size. It does not depend on stored scope sets.

### D12. New work is store-only

Governed views exist only in store mode. File mode keeps its frozen function route. Task 8.1 of `make-vault-store-canonical`, at D15 step 2, deletes it. This is open question 1.

## Invariants

1. Every answer comes from the currency proof (D3), the stale route or a named exception (D4). A stale row never answers, and a page without an answering row is absent for a filtering caller.
2. Unresolved membership, a blocked admitted view, an unbound connection or a page in the pending lineage set never releases a row to a filtering caller.
3. A container child is a named exception. `_decide_path` releases it only while its bound parent is at `LEVEL_FULL` and still has the bound hash (`container_parent_allows` at `egress.py:2408`). Once container children get a stored row (D4), the governed views name the same join on the parent's level in the admitted view as the mechanism.
4. A converted reader reads page-bearing derived tables only through governed views.
5. No caller verdict is stored. An in-process memo is allowed only when its key covers every input that it reads. Today that means `_DECISION_MEMO`, the kept decisions of D14 of `make-vault-store-canonical`, `admission_memo`, the admitted statistics and D13's map.

## Deliberate differences

Each difference follows from "withheld pages are absent". Open question 2 asks the owner to confirm the rule.

- **Candidate slots.** `find` draws its pool from `named_pages`, so withheld pages stop using candidate slots (`_OVERFETCH_CAP` at `egress.py:3447`, `pool_limit` at `egress.py:3450`). A restricted caller can get more visible hits, never a hidden one.
- **Deadline cut.** A restricted read cut by a deadline refuses with a retry outcome and does not serve a partial result.
- **Pending derivation.** A page whose derivation is pending is absent for filtering callers until it is derived.
- **Re-derivation window.** After a release upgrade or a policy-document edit, an inheriting page is absent for filtering callers until the scope-set pass re-derives its row. Under a policy with a sensitivity selector, a policy-document edit makes every page absent until the pass completes. After a source edit, its parts and frames are. A grant that a session holds, the purpose and audience that a caller presents, and a tombstone open no window.

Four cases stay exceptions to "as if absent", as they are today:

- bridges, which disclose an L4 abstraction of withheld sources;
- pending identity duplicates (`pending_identity_candidates` at `egress.py:2902`);
- name-mention ambiguity;
- the write-path checks. The collision, spelling and folder-steering checks (`vault.py:8026`, `vault.py:8131`; `path_variants.py:103`) see withheld pages. A write to a spelling that a withheld page holds either lands at that spelling, through folder steering (`vault.py:8075`), or is refused for a leaf collision. That is an existence signal that the change keeps on purpose, because a store must not hold two case variants.

## Parity proof

1. **Equality check.** Run it on a small generated vault, for each drill caller layout and each registered read that has an argument generator: `R(vault, V) = R(vault minus V's withheld pages, V)`. Normalise revisions, cursors, receipts and timestamps first. The base-commit run lists its differences. Each one must map to a named difference or exception, or be fixed.
2. **Canary run.** Run every registered read, enumerated from the registry, under a filtering caller. It fails on any canary path, title or count. A new read joins it with no test of its own. The equality check also needs the read's argument generator.
3. **Authorizer** in record mode over the same run.
4. **Old against new,** for each converted reader, recorded in its pull request.
5. **Staleness and fail-closed cases,** one each:
   - page commit, parent change, policy-document edit and release upgrade;
   - under a sensitivity policy, a parent's class rises with no byte change, and its part is absent until the pass re-derives it;
   - a filtering writer's write-path existence check sees a withheld page, as today, and a case-variant sibling is refused;
   - a conflicted policy, a part during a pass, a page in pending lineage, a detached Records command and an inbound title link;
   - sensitivity publication and pending lineage;
   - session grant and tombstone;
   - blocked policy, unresolved principal, unresolved membership and unbound worker;
   - migration, rollback and git revert.

These run in the pull request tier only when a reader or a governance module changes, and in full on `main`.

## Scale budget

The change keeps the declared store-load budgets (`store-load-drill` and its four bars in `src/exomem/request_latency_contract.json`). The load target is 20,000 pages, 120,000 edges and a hub with 10,000 inbound links.

| Bar | Budget | States |
|---|---|---|
| Owner, first request | 300 ms | cold service |
| Caller, first request | 2 s | cold service; first after policy change |
| Caller, later requests | 1 s | first after commit; registry pass; warm |
| Warm-up | 30 s | cold service |

- **Owner.** An unfiltered caller does no filtering.
- **Stale route and named exceptions.** Each is today's route doing today's work. A page that is absent costs less to read than a released one. So "first after policy change", the pass after an upgrade and the registry pass stay where they are today. This is unverified. The drill dispatch of each batch proves it.
- **Per request.** One decision for each distinct scope set, plus the named exceptions, which are memoized.
- **Per row.** SQL index probes. Python runs only for rows on the stale route and for named exceptions, and after the first touch those are memo lookups.
- **Writes.** One membership evaluation for each derived page. A pass costs one for each page, on the store thread and outside the warm-up. A release upgrade or a policy-document edit starts a pass. A session grant, the purpose and audience that a caller presents, and a tombstone start none.
- **Statement count.** A hub's visible inbound count is one statement.

## What it deletes

In store mode, as each family converts:

- the loop of `_stored_admission_many` (`egress.py:2510`) for converted readers;
- the published verdicts and the `_page_signatures` walk, for `find` admission (`lexstore.py:7134`, `lexstore.py:14346`);
- after D7, in `GraphView`: `_kept_many` (`epistemic_graph.py:17778`), the store branches of `target_changes` and `_withheld_name_keys`, the restricted `_derive` (`epistemic_graph.py:17656`) and the homonym cache (`epistemic_graph.py:16493`);
- the visibility loop of `_select_inbound_wikilinks` (`src/exomem/vault.py:10232`).

What stays:

- D13's map, for the stale route;
- `_decide_path`, for exceptions, presentation and the backstop;
- the admitted statistics.

The function route goes at D15 step 2.

## Migration, rollback and failure modes

1. Migration stages the rows.
2. Verification compares them with one derivation.
3. The owner pass fills older stores.

Store-mode rollback drops the table. A git revert leaves an ignored table. A re-upgrade re-derives it, because the epoch carries the release version.

Failure modes:

- **An epoch input other than code is missed.** `subject_inputs` stays its single source, as for D13's header.
- **Collection layers swell the named exceptions.** The measurement gate of batch 1 catches this.
- **A family is denied while one of its readers is unconverted.** That read errors. Record mode in CI runs first to prevent this.
- **A pass uses CPU on a large vault.** It runs in the background, in bounded batches.
- **FTS rows stay unguarded.** One reader module serves them, and the canary run covers it.

## Alternatives

- **B, a function over read-time membership.** It is now this design's stale route. It is not the main path: it costs Python on every row and cannot resolve links in SQL.
- **C, stored verdicts for each caller.** Rejected, as in the closing paragraph of D13 of `make-vault-store-canonical`. Rows grow with views times pages, a policy-document or grant edit rewrites every view, and each invalidation path is a new way to serve a stale answer.
- **Reuse.** PostgreSQL row-level security is the mature form of this pattern. SQLite has nothing like it, so governed views plus the authorizer are the closest equivalent. A Zanzibar-style service would need its own materialised index to filter lists, and it cannot express purpose narrowing or how rule options combine.

## What this design claims, and what it does not

**It claims**

- **One relation.** A converted reader filters through one admitted relation, in SQL, before `LIMIT`, `COUNT` and recursion. Decisions are made once for each scope set for each request, and links resolve for each view after batch 3.
- **No stale answers.** A stored scope set answers only under the full currency proof. Only a simple page is re-evaluated from its stored subject. Every other page waits for the pass.
- **Fail closed.** For a filtering caller, a blocked policy, an unresolved principal, unresolved membership or an unbound connection releases nothing.
- **CI catches a skipped relation.** CI fails on any protected-table read outside a governed view, and on any canary leak, across all registered reads.
- **Production defence in depth.** A fully converted family is refused outside governed views, and the scalar terminal check re-decides every path that a result names.
- **Budgets.** The declared store-load budgets stay met, because the stale route and the named exceptions are today's work, and an absent row costs less to read.

**It does not claim**

- That the authorizer stops deliberate bypass, or covers the FTS tables, the byte chokepoint or Python caches (the resident resolver, catalogue rows and the working-set index).
- That a new reader needs no test at all. The canary run covers it. The equality check needs an argument generator.
- That this change closes tasks 3.2 or 3.6, or improves latency.
- That D13's memo is deleted. It becomes the engine of the stale route.
- That no caller-related memo exists. Memos keyed by all their inputs remain.
- That timing channels close.
- That a deadline refusal is independent of withheld rows.
- That FTS5 `bm25()` ranks restricted callers.
- That governed views filter content columns.

## Batches

1. **Scope-set table, epoch, pass, currency proof and the named-exception count.** Dark: no reader uses it. Risk: stored data. Revert: git revert.
2. **Admitted view, binding, governed page views, the authorizer in CI record mode, and the equality and canary checks.** It also converts identity resolution and the page listings that read store tables. Risk: disclosure. Revert: git revert.
3. **D7, equivalence proof first.** Risk: stored data. Revert: git revert. If the equivalence fails, batch 4 keeps homonym-group re-resolution.
4. **Every reader of the graph and inbound families,** then production deny for those families, then the deletions. The readers are `neighbors_for`, `graph_context`, relation participants, `read_connections`, `relation_census`, `topic_brief`, `unit_embeds`, `unit_moves`, `epistemic_dimensions`, `dreamer_families`, the viewer map, `list_inbound_links` and the move-or-delete inbound check. Risk: disclosure. Revert: git revert.
5. **Admission for `find`, `ask_memory`, the working set and activation (D8).** Risk: recall behaviour. Revert: git revert. It depends only on batch 2.

## Working with the sensitivity change

The sensitivity change lives on its own branch and changes different requirements.

- Its derivation publication re-derives the scope-set row of each page whose `effective` value it publishes, in that transaction. The row records the generation. It also adds the scope children (parts and frames) of those pages to `scope_set_queue` in that transaction, so a parent's class change with no byte change reaches them.
- Its facts that name no path, such as counts and link names, come from the governed views instead of separate checks.
- "Class" names two things in the code: a scope set (this change) and a detector class (a scope selector). This change writes "scope set" for the first.

## Open Questions

Questions 1 and 2 are pending. Neither is decided. Question 3 is deferred until batch 1 has a measurement.

1. **Store-only graph and curation features.** May new graph and curation features ship for store-mode vaults only? A file-mode vault would answer that the feature needs store mode. File-mode vaults include any vault not yet migrated, and a Windows vault until native acceptance. Otherwise every batch pays for parity again.
2. **Withheld pages are absent as the single rule.** Does the owner accept "withheld pages are absent" as the only rule? It has five effects that a restricted caller can see:
   - `find` returns more visible hits.
   - A read that a deadline cuts refuses and says to retry or narrow.
   - A page whose derivation is pending stays absent until it is derived. That is normally under a second, which is unverified at the load target.
   - After a release upgrade, a policy-document edit (scopes, rules or grants) or a source edit, inheriting pages stay absent until the scope-set pass re-derives them. Under a policy with a sensitivity selector, a policy-document edit makes every page absent for filtering callers until the pass completes. A session grant, the purpose and audience that a caller presents, and a tombstone cause no such window.
   - A page whose access cannot be resolved for a moment stays absent for a filtering caller for up to ten minutes. Today the per-path chain recovers on the next request.

3. **Deferred: the absence window after a release upgrade.** If batch 1 shows that the pass takes too long at the load target, the owner decides what to do about it, with the measurement. The epoch keeps the release version until then.

Three points are decided and open to objection:

- Records rows stay on `RowFilter`, and collection-view pages join later (D4).
- The epoch includes the release version, so each upgrade runs one background pass.
- The authorizer runs in CI record mode first, then denies in production one family at a time.
