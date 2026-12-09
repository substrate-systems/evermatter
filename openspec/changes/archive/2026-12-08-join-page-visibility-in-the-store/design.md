## Context

`make-vault-store-canonical` made the single store the source of truth for pages. D13 of that change decides a stored page by its scope set, with no stat and no parse. So the file system is no longer the cost. Four problems remain.

1. **Governance hands each reader a function.** A reader takes `keep: Callable[[str], bool]` or `visible: Callable[[str], bool]`. `src` holds about 40 and about 110 such parameters. Some readers also get a batch route on the side (`Admission` in `src/evermatter/published_admission.py`). So each reader filters after it reads, and decides alone where to filter, how to count, what a cut reveals and what to cache.
2. **Membership is not stored, so SQL has nothing to join on.** Membership evaluates the live policy at read time (the module docstring of `src/evermatter/governance/membership.py`). The cost sits in process memory: D13's memo of scope sets (`_SCOPE_MEMOS` in `src/evermatter/governance/page_admission.py`) and several verdict caches that each invalidate differently.
3. **Link rows hold the owner's resolution.** A restricted reader re-resolves each link whose candidates mix released and withheld pages (`GraphView.target_changes`, `GraphView._withheld_name_keys` and `_homonym_paths` in `src/evermatter/epistemic_graph.py`).
4. **File-mode parity doubles every path.** The restricted code forks on the vault mode about 20 times across `egress`, `epistemic_graph`, `vault` and `working_set`.

The code already states the rule that this change makes structural. A derived structure "decides its candidates before it counts, ranks or emits them, so what it returns reads as if the withheld pages were absent" (`restricted_release_filter` in `src/evermatter/governance/egress.py`).

The worth of the change is correctness by construction, the end of per-reader filtering, and the end of file-mode parity for new work. It is not a latency change. The change keeps the declared store-load budgets and claims no speed-up.

## Goals / Non-Goals

**Goals**
- One admitted relation for each request. A converted reader filters in SQL before `LIMIT`, `COUNT` and recursion.
- Decisions for each request grow with the number of distinct scope sets, not with the number of pages.
- One membership kernel. The store holds its output.
- Links resolve for each caller's view, in SQL.
- A reader that reads a protected table outside a governed or trusted view fails CI. In production it fails closed once its table family is fully converted.
- Every declared store-load budget stays met.

**Non-Goals**
- No change to a disclosure threshold, the policy language, the release kernel, the connector ceiling or the audit record.
- No stored caller verdict.
- No change to file mode. It keeps its function route, frozen, until D15 step 2 retires it.
- Records rows stay on the collection governance layer.
- No defence against in-process code that bypasses the governed views on purpose.
- No fix for timing channels.
- No latency claim. The change does not close tasks 3.2 or 3.6 of `make-vault-store-canonical`.
- No vocabulary in code (registry rule C4). The change reads levels, flags and closed attributes that a registry schema declares, and it branches on no entry key.

## Decisions

### D1. The scope set lives in its own derived table

Three new tables:

- `page_scope_set(path PRIMARY KEY, sha256, epoch, state, scope_set_id, inherit_path, inherit_sha256, sensitivity_generation)`;
- `scope_set(scope_set_id, scope_ids UNIQUE)`;
- `scope_set_queue(path PRIMARY KEY)` for pages that wait for the scope-set pass.

`inherit_path` carries an index. `inherit_sha256` is the hash of the parent bytes that the evaluation read. `state` is `resolved` or `unresolved`. An unresolved membership is never stored as an empty scope set.

**Simple.** This change uses "simple" for one thing only: the stored fact `page_admission.simple = 1` (`simple_page` in `src/evermatter/governance/page_admission.py`). A page is simple when it has no scope parent and carries no RAW marking. A part, a frame and a RAW-marked page are therefore not simple. Every later mention of a simple page in this change, its specs and its tasks means this fact.

This is a new owner object. `page_admission` and `FACTS_VERSION` do not change. An older build treats a newer owner version as current (`_owners_behind` in `src/evermatter/vault_store/rederive.py`) and never reads the table. So a git revert leaves an ignored table, and D13's facts keep serving. Store-mode rollback drops the table through `store_mode_objects` (`src/evermatter/collection_store/schema.py`).

The derivation writes the row where it writes the admission facts (`page_admission.replace_row`, called from `_write_lexical_and_identity` in `src/evermatter/vault_store/derive.py`), through the unchanged membership kernel. It derives a simple page's row through `evaluate_subject` and a part's or frame's row through `evaluate_snapshot` (`src/evermatter/governance/membership.py`), which reads the parent live. A part takes the parent's scopes. A frame takes the parent's scopes and its own. It writes no row under a blocked policy and adds the page to `scope_set_queue` instead (`scope_sets.replace_row`), so the pass derives the page once the policy recovers (D2). The queue entry, not the epoch, brings the pass back: a policy that recovers to the content it had before the block returns an epoch that the pass already finished. The derivation never reads the access file, so a fail-closed access file affects no row and no epoch. A conflicted policy serves its last good compile with an unchanged fingerprint (`Policy.conflicted` and `_load_unguarded` in `src/evermatter/governance/policy.py`), so the derivation writes rows under it. A blocked policy compiles with empty scopes (`_blocked` in `src/evermatter/governance/policy.py`), and an empty policy evaluates to the empty set (`evaluate_subject` in `src/evermatter/governance/membership.py`).

The derivation writes a row for a simple page, and for a single-level part or frame. Five kinds of path get no row: a container child, a part or frame whose parent is not a simple page, which includes a parent that itself inherits (the multi-level refusal in `ParentSubjects.scopes`, `src/evermatter/governance/membership.py`, which applies under `held_only`), a RAW-marked page (whether or not it has a parent), any other page that is not simple and is not a single-level part or frame, and a non-Markdown artifact, which is not a page. The named exceptions decide the first four kinds (D4). The per-path chain decides an artifact only when a caller names it.

A child takes two things from its parent, and both follow from the parent's bytes: the scopes that the kernel reads, and the fact that the parent is simple. The child's derivation reads that fact only from admission facts that describe the parent's current bytes. Without them the child's row is `unresolved`. A row records the hash of the parent bytes it was derived against.

A parent's derivation adds a child's path to `scope_set_queue`, in its own transaction, when the parent's hash differs from the hash that the child's row records. A registry, owner or parser pass derives a parent again from unchanged bytes, so it queues no child and every child keeps answering. A queued child's row fails check 3 of D3 until the scope-set pass drains the queue.

A part or frame whose parent is not simple holds no row, so no row names that parent. The parent's derivation finds such a child by its place: the frames folder of the parent (`membership.inheriting_folders`, which builds the folder with the same `frames_dir_for` that `inheritance_edge` compares against). A part never sits in the store, because a dot-named parts folder has no owner and a RAW-marked Source's parts are RAW-marked, so no parts folder is searched. It queues the pages without a row in those folders when the parent is simple after the derivation, or is removed, and held no resolved simple row before it. The pass then gives each such child the row that one derivation from the files gives it. The derivation queues no intent for them, so the derivation backlog does not grow. The derivation publication of the sensitivity change adds the scope children of each page whose effective classes it publishes to the same queue, in the same transaction. Together these cover a parent whose class changes with no byte change.

### D2. The epoch

The epoch is a digest of only the inputs of a stored scope set:

- the release version;
- a scope-set version;
- `FACTS_VERSION`;
- `membership.subject_inputs`.

The epoch holds no access-file input. Recall exclusion is not stored (D5).

`membership.subject_inputs` digests the vault root, which the epoch takes resolved (`state_paths.resolved_vault_path`) so that a symlink or a relative spelling of the same vault keeps the epoch, the compiled policy's fingerprint, the managed-root folder name and a digest of the connector requirement. The fingerprint hashes every scopes, rules and grants document of the policy (`_content_fingerprint` in `src/evermatter/governance/policy.py`). So `subject_inputs` already covers the scope definitions (`policy.scopes`, `residual_scope_id`), and an edit to any of those three document kinds, a policy-document edit, moves the epoch. No separate scope-definition digest is added. A session grant, the purpose and audience that a caller presents, and a tombstone are not in the epoch: the admitted view applies them for each request, and they touch no stored row. The organisation cap is a rule of kind `org_cap` (`_RULE_KINDS` and `Rule.kind` in `src/evermatter/governance/policy.py`), so it moves the fingerprint like any other rule.

The release version makes every upgrade re-derive. So a change to the evaluation code cannot leave a stale stored scope set. An example is the case-insensitive path selectors of the sensitivity change (its D8).

The store thread runs the pass in bounded batches, as a scheduler tick. The warm-up does not wait for it. The pass runs once for each epoch, with a watermark, as the registry pass records its progress in `PASS` (set by `settle` in `src/evermatter/vault_store/rederive.py`). It records one last-completed epoch, as `REGISTRY_REVISION` does (also set by `settle`), and keeps no set of epochs, so a return to an earlier epoch runs the pass again. It covers every page that has no current resolved row: a page in `scope_set_queue`, a page with no row, a page with an `unresolved` row and a page with an old epoch. A page that gets no row by design is recorded as visited in that pass. The pass does not visit it again until the epoch moves, the page changes, or the parent that a part or frame would inherit from becomes simple or is removed (D1). The pass retries the `unresolved` rows in sweeps, on a doubling delay that stops at ten minutes. The delay is one value for the vault, kept in memory, so the pass keeps no state for each page; a sweep rewrites each row it visits. A queue entry for any page, or an epoch move, resets the delay to zero. A page stays absent meanwhile. The cap bounds how long a transient failure hides a page. Once the delay reaches its cap, a page that stays unresolved costs six evaluations an hour; a reset starts the doubling again, which costs about fourteen in its first hour. So a page derived under a blocked policy, a transient `unresolved` row and a child derived before its parent are all retried, and none waits for an edit. A kernel error for one page leaves that page's row `unresolved`, logs a warning at each try, and fails neither the page's commit nor the rest of its batch. An error that does not clear, such as a malformed fact or a defect in the kernel for that page, keeps the page absent until the page changes or the epoch moves. A frame whose parent was removed stays `unresolved` the same way until its parent returns or the frame is removed. A page derived while the policy was blocked has no row and stays absent after recovery until the pass derives it. The pass re-derives queued children first, then rows that inherit, then simple rows. Once for each epoch, it also deletes the `scope_set` rows that no `page_scope_set` row references. A registry pass moves the epoch only when it changes `subject_inputs`.

This reverses a sentence of D13 and of `membership.py`: "a policy edit needs no rebuild". A policy-document edit now starts a background pass. Reads stay correct while the pass runs: a simple page takes the stale route, and any other page without a current row is absent until the pass reaches it (D4).

### D3. The currency proof

A row answers only while all five hold:

1. Its path and `sha256` match `store_pages` at the request's snapshot.
2. Its epoch equals the request's epoch.
3. Its `inherit_sha256` matches the parent's current hash.
4. Under a policy with a sensitivity selector, its `sensitivity_generation` equals the page's published generation. The page is also outside the pending lineage set.
5. Its path is not in `scope_set_queue`.

A row that fails check 3, 4 or 5 never takes the stale route.

Three terms in check 4 come from the sensitivity change. A sensitivity selector is a scope selector over a page's effective sensitivity class (its D7). The published generation is the page's `generation` in `page_sensitivity`, which rises whenever its `effective` value changes (its D1 and D3). The pending lineage set holds the pages that a commit marks pending when it changes sensitivity lineage, until a derivation publication retires them (its D5 and its requirement "A commit marks affected lineage pending").

The derivation publication of the sensitivity change re-derives the row of each page whose `effective` value it publishes, and queues its scope children, in that same transaction. The commit does not. A proof that only compared `sha256` would miss a source's change of class, which the page's own hash does not move (its D3, "Rejected: inheritance in `page_admission`").

### D4. One stale route, named exceptions, otherwise absent

**Stale route.** It applies only to a simple page (D1) whose admission facts are current at the snapshot and whose row fails only the epoch check, under a policy with no sensitivity selector. A SQL function evaluates the stored subject through `evaluate_subject` and memoizes the scope set in D13's map (`_SCOPE_MEMOS` in `page_admission.py`). When the admitted view holds no level for that scope set, the function decides it and adds it to the view. The function takes the policy and header from the bound admitted view, never from `read.request_memo`. The route recomputes no recall-exclusion flag. In a version-1 vault with legacy registry storage, its registry lookup can stat registry files (`_legacy_storage` in `src/evermatter/vocabulary/instances.py`). The admitted view memoizes that lookup for the request.

**Named exceptions.** `_decide_path` decides these before the request's first governed statement, and `_DECISION_MEMO` (`egress.py`) memoizes them. The memo holds at most 32,768 entries (`_DECISION_MEMO_CEILING` in `egress.py`):

- bridges;
- paths that an active session grant names (`active_session_grants` in `src/evermatter/governance/authorization_session_authority.py`);
- RAW-marked paths for a caller with RAW authority, or with a release grant that names the path for this audience, surface, issuer and purpose (`permits` in `src/evermatter/governance/raw_protection.py`). A RAW-marked page is absent for any other non-owner;
- container children, collection layers, payload trees and frontmatter disagreements;
- a part or frame whose parent is not a simple page, for any reason: the parent inherits, is a collection layer, a bridge, a payload tree, a container child, RAW-marked or anything else that is not simple (the census counts these as `parent_not_simple`);
- any other page whose facts are not simple, except a single-level part or frame whose parent is simple, which holds a row;
- failed intents, decided from their bytes.

A named exception's level replaces any row level that the page holds. The two never combine. A non-Markdown artifact is not an eager named exception: it holds no row, and the per-path chain decides it only when a caller names it. No governed view releases a page that has no current row unless that page is a named exception for this caller.

**Absent.** A filtering caller does not see a page without an answering row in three cases, until the store derives its row:

- a page with a pending derivation intent;
- a page in the pending lineage set, or any page whose proof fails under a policy with a sensitivity selector;
- a part, frame or inheriting page whose row fails its proof.

Absence depends only on the page's own state and its parent's: the parent-hash check of D3, and the pending lineage set. The request door already waits up to one second for pending intents (D2 of `make-vault-store-canonical`).

**Measurement gate.** Batch 1 measures the count of named exceptions on the drill vault and on a copy of a real vault, counting container children and payload-tree pages as well as collection layers. The gate compares the eager exception count, the named exceptions that `_decide_path` decides before the first governed statement, with the memo ceiling of 32,768 entries. A count near the ceiling would evict decisions that the same request still needs. If the count is large or near the ceiling, two remedies come before any reader converts:

- Collection views get a scope set from collection governance metadata, in the shape of `RowFilter` (`src/evermatter/collection_store/governance.py`).
- Container children get a stored row, derived through `evaluate_snapshot`, with the parent-hash check of D3 and the queue rules of D1. The release rule comes with it: a stored row admits the child only while, for this caller, its parent is at `LEVEL_FULL` and the parent's sidecar decision is full (`container_parent_allows` in `egress.py`, which checks both). The governed views express this as a join on the parent's level in the admitted view. Until the remedy lands, container children stay named exceptions.

Batch 1 also measures the absence window after a release upgrade at the load target: the time until the watermark of the pass covers every page. The epoch keeps the release version. If that window is too long, the owner decides, with the measurement in hand (open question 3). The change does not switch the epoch silently.

### D5. The admitted view

The request builds its default admitted view at first use. A governed statement for a different caller or purpose needs its own view. `StoreSnapshot.governed` binds the explicit caller and purpose for the statement's context, then restores the previous binding. The request keeps one view per caller and purpose until it ends. An admitted view holds:

- **Filtering.** Whether `restricted_release_filter` returns a filter (`egress.py`). That covers a fenced owner, RAW authority and a bound writer's collection views. For an unfiltered caller, the scope-set predicate is switched off once for each statement. Tombstones still apply.
- **Blocked.** The policy is blocked (`policy.blocked`), the principal is unresolved, or the connector boundary is unavailable. A blocked filtering caller gets no rows from any governed view, because each egress site refuses first today (`direct_text_references_verdict` and `annotate_hits` in `egress.py`).
- A level for each scope set: `decide` once, with the connector's `permits_scopes`, the audience, the purpose, the standing grants and the organisation cap.
- The named exceptions with their levels, the tombstone list and the sensitivity flag.
- The parsed access configuration and its fail-closed state, read once for the request. A reader that filters recall exclusion calls `_excluded_under` (`src/evermatter/access.py`) through a SQL function, not declared deterministic because its answer follows the request's binding, that is registered on the bound connection. The function reads this configuration and memoizes its answers for the request. While the access file is fail-closed, it excludes every path, as today: `find` and embedding refuse the whole vault (`is_indexable` and `access_tier` in `access.py`), and a reader that does not call it is unaffected. No stored row holds the answer, so recovery needs no pass.

One helper binds the admitted view wherever a request scope is installed: `request_snapshot`, `page_snapshot_at_pin` (`vault_store/read.py`) and `pinned`. `snapshot()` (`vault_store/read.py`) binds the admitted view to every connection that it opens for the request, including the connections of inherited-context workers. It unbinds the view on release. On a connection with no bound admitted view, the view predicate raises an error and the statement fails. It never returns empty results, so a missing binding shows as a failure and not as an empty answer.

A background builder binds an explicit system view. What it builds is caller-independent, and the path that serves it must still filter.

### D6. Governed views filter rows and expose one line of context

The store creates the TEMP views when a connection opens, before `PRAGMA query_only=ON` (`_open_read_only` in `src/evermatter/collection_store/connection.py`). A probe on a stock SQLite shows that `query_only` refuses DDL afterwards. Batch 2 repeats the probe on the bundled SQLite.

- Inner views with a per-connection random name do the base reads. The public names wrap them.
- Predicates read the bound admitted view through SQL functions inside uncorrelated subqueries. In the probe, SQLite runs these once for each statement. Batch 2 confirms it.
- `released_pages` and `full_pages` expose identity and metadata columns. `named_pages` and `notice_pages` expose `path` and `level` only, because a notice carries no path, title or metadata (`_notice` in `egress.py`). No view exposes body or excerpt text, with one exception: `released_inbound` exposes `inbound_links.context`, the source page's line that holds a link, only where the source page's level is at least `RELEASE_FLOOR` (an excerpt). `list_inbound_links` already shows that line for each visible source (`InboundLink.context`, emitted by `InboundLink.as_dict` in `vault.py`; the `inbound_links` table from `create_inbound_schema` in `vault.py`), and the inbound list is of little use without it. `released_inbound` also exposes `raw_target` under the same rule, because `list_inbound_links` returns it on every row (`InboundLink.as_dict`) and `context` already quotes the same link text. Both follow the source-level rule above plus the target gate below, which empties the whole result when the target is withheld. Other content stays with today's per-page presentation (`annotate_hits`, `read_memory`), which receives the level.

| View | Level | For |
|---|---|---|
| `named_pages` | 1 and up | the pages a caller may know by name: `find` admission (D8). Identity resolution applies the same floor in egress (`_visible_candidates`) and reads its owners on trusted views (D9) |
| `released_pages` | `RELEASE_FLOOR` and up | lists, graph, links, counts |
| `full_pages` | `LEVEL_FULL` | dataset values and history |
| `notice_pages` | 1 to 4 | notices that `find` shows in spare slots |

Built on these:

- `released_links` serves dependency rows whose authoring page is released. It keeps the authored target for the D7 resolver.
- `released_edges` and `released_nodes` filter owned graph rows before the reader applies a limit or count. The reader still checks that both ends and the authoring page are released.
- `released_units` serves the unit identities (`store_unit_ids`) whose parent page is released: a join to `released_pages` on `parent_path`, exposing the id, `parent_path`, `parent_ref` and anchor. A unit whose page is gone belongs to no caller. `released_unit_parents` serves the parent refs (`graph_parent_refs`) of released pages.
- `released_inbound` and `released_inbound_sources` govern inbound rows and stems for the owned pages that support them.

The D7 fallback keeps the current resolver for a released authored source. Graph derivation still uses the Knowledge Base corpus. Inbound reads also cover unowned sources in the vault corpus. Keep the existing keyed lookup and release check for eligible unowned candidates before they affect a reply, limit or basename count. A governed join on `released_pages` cannot decide those candidates.

`released_inbound` keeps the inbound scan rule (`_select_inbound_wikilinks` in `vault.py`). A link counts only when its text, with the anchor removed, equals the target's full path, its path without `Knowledge Base/`, or its basename when that is unique among released pages. A link by a frontmatter title that differs from the basename does not count, and `find_inbound_wikilinks` defaults to `lineage=True` (`vault.py`), so a link by a prior path does count. The reader resolves the prior paths with `lineage_link_targets` (`vault.py`) and reads the rows for each of them.

The target gate stays a reader-side check, as in `op_list_inbound_links` (`src/evermatter/commands.py`): a target that the caller cannot see, and a target that does not exist, return the same empty result. A view cannot express it, because every inbound row's own `path` is a permitted source, so nothing about the row looks withheld. A reader of `released_inbound` therefore applies the target gate first. `raw_target` stays exposed behind that gate, so `list_inbound_links` keeps its payload and the old and new routes agree.

D9's registry classifies every table of the store file as mapped to one of these views or excluded with a reason.

### D7. Link candidates resolve for each view, before the graph readers convert

If the rank proof passes, store `link_candidate(name_key, candidate_path, axis_rank)`, keyed by the link's name key. Source pages reach name keys through `graph_dependencies`. So a new homonym adds one row and does not touch every page that links the name.

For each view, the released candidates with the lowest rank win:

- one winner: the link is resolved;
- several winners: the link is ambiguous;
- none: the link is unresolved. A reader that reads placeholders gets a placeholder. A reader that drops them gets nothing.

The rank query must match `_normalize_wikilink` with `visible` on the homonym cases of task 3.5 of `make-vault-store-canonical`. The migrated general resolver chooses an unowned exact root path that `released_pages` omits. This refutes the broad rank claim. Graph rank equivalence within the graph’s eligible corpus remains unproved. Batch 4 keeps homonym-group re-resolution and its placeholder handling. The candidate table and the resolution deletions depend on a passing proof.

Name mentions keep vault-wide ambiguity. The entity-mention change accepted that disclosure. It is not a consequence of this rule.

### D8. Ranking takes the statistics of the pages the view names

A restricted `find` takes its admission from `named_pages`, and its ranking statistics come from the same set. So withheld pages no longer shape search order, and a page that matched only through a withheld child's text no longer ranks. The passage lane of `ask_memory` and `search` serves only a caller with whole-namespace content authority (`passage_evidence._require_authority`), so no caller with a withheld page ranks there. If that changes, the lane ranks a filtering caller's lexical matches over statistics drawn from the page cut (D9), with no FTS5 `bm25()` and no document count of the whole embedding sidecar. The BM25 statistics stay with `_admitted_corpus_statistics` (`src/evermatter/lexstore.py`), keyed by the admitted relation's content and the generation, never by the caller.

FTS5 `bm25()` never ranks a filtering caller. It uses whole-corpus statistics, which would open a document-frequency channel that today's code closes.

### D9. The authorizer is an honest-mistake guard, introduced in stages

The authorizer guards against honest mistakes by code in this repository. It is not a security boundary.

**Static rules** apply to every plain request reader, the owner's included:

- Allow SELECT, READ, FUNCTION, RECURSIVE, TRANSACTION and a closed list of reader PRAGMAs. FTS5 issues `data_version`. Only `busy_timeout` can set a connection value, so a budgeted read can stop waiting. Deny every other action, including DDL and ATTACH.
- Allow a read of a protected table only when the innermost view is one of the connection's random-named inner views or trusted views. In the probe, a CTE named like a public view is refused, while recursive walks and counts over governed views work.
- The rules never depend on the request, because SQLite authorizes at prepare time. A cached statement therefore stays valid across requests.

Batch 2 repeats each probe on the bundled SQLite. The existing action whitelist of `_head_only` (`collection_store/connection.py`) is the pattern.

**Trusted access.** A trusted system view reads a protected table whole. Four kinds of reader hold one: governance kernel reads, background builders, writers with their existence and integrity checks, and reads of paths that the caller names (the byte chokepoint, point metadata, link-target existence, identity rows). From batch 4 two more kinds hold one: a restricted graph reader that cuts the trusted source to its released rows (`graph_released.Released`) before any limit or count, and a restricted reader that checks each row's pages before it counts ("How batch 4 reads its tables" below). Only `governance.trusted_views` hands out their names, through `name` and `source`. A grep for `trusted_views.`, `_trusted(`, the wrappers of `source` (`trusted_source(`, `unit_source(`, `edge_source(`) and `Released.of(` lists every holder. A trusted read that serves a caller returns paths, and the terminal postfilter (D11) decides each of them. That postfilter does not reach a count, a total or any other figure built from rows, so a reader that counts pages for a caller filters each row before it counts, or reads a governed view. The Records query reader (`open_query_reader`) binds the governed views but installs no authorizer, so record mode does not see a page read made through `page_snapshot_at_pin`.

**What is protected.** The guard covers the vault store database file only. In store mode that file holds the owner tables, the lexical catalogue, the graph, inbound and unit tables and the collection-schema store tables, Records tables included.

**The registry.** One registry, kept in code next to the CI schema-walk check, classifies every table of the store file as `mapped to <view>` or `excluded: <one-line reason>`. The registry is authoritative. The table below summarizes its mapped entries and the batch that protects each. The check works as follows:

1. It opens a migrated store and lists the tables with `PRAGMA table_list`. The schema fixes that set, so this is a closed list and not a guess.
2. An FTS5 shadow table follows the entry of its virtual table.
3. It fails on any table that has no entry, and names the table.
4. It decides nothing by column names.

A mapped table becomes protected with the batch that converts its readers. `page_scope_set` is protected from batch 2, because the batch-2 inner views read it. The registry lists each Records table by name as excluded, because Records disclosure comes from the collection governance layer. Records readers still take page visibility as callables (`_Reader.block` in `subject_records.py`, `_refs_resolver` in `due_state.py`, `_named_current_page` in `working_set_state.py`), so this change's goal of no per-reader filtering does not reach them yet.

| Table | Holds | Governed view | Protected from |
|---|---|---|---|
| `store_pages` | path, body, metadata | `named_pages`, `released_pages` and `full_pages`, which expose path, level and metadata and never `body`. The byte chokepoint reads a body through a trusted view | batch 2 |
| `page_admission` | path, subject | read inside the inner views of every page view, for the stale route | batch 2 |
| `identities`, `prior_paths` (`memory_refs.py`, `prior_claims.py`) | a path with its id; a prior path with the page that claims it | trusted views for every reader. A caller's identity resolution (`resolve_visible_identifier`) already drops each owner below `LEVEL_NOTICE` as if it were absent (`_visible_candidates`), at a cost bounded by the owners of one id, so a join to `named_pages` would repeat that filter | batch 2 |
| `page_scope_set`, `scope_set`, `scope_set_queue` | path, scope ids | read inside the inner views for the currency proof. The derivation and the pass read trusted views | batch 2 |
| `store_unit_ids` | `parent_path`, anchor | `released_units`: the parent page must be released | batch 4 |
| `store_relationships` (`_migrate_to_21` in `collection_store/schema.py`), `store_relationship_history` | `target_page_path`; history reason text | no governed view. A restricted reader reads the trusted source and checks each row's pages before it counts (`unit_edges._visible_relationships`). A history row follows its relationship | batch 4 |
| `store_unit_block_names`, `store_unit_block_conflicts` | path, block name | no governed view. Only the owner's block-name review (audit's block-name findings are the owner's) and the writers read them, on the trusted source | batch 4 |
| `store_unit_referrer_reviews` | source and target path | no governed view. A restricted reader reads the trusted source and checks each source page before it counts (`referrer_review.pages` with `owner=False`) | batch 4 |
| `graph_nodes` | path, title, `text` | `released_nodes`, which exposes identity and metadata columns and not `text` | batch 4 |
| `graph_edges` | source and target paths | `released_edges` | batch 4 |
| `graph_unit_links` | source path, unit target | the trusted source, cut to released authoring pages by `graph_released.Released` | batch 4 |
| `graph_parent_refs` | path | `released_unit_parents`, the parent-ref part of `released_units` | batch 4 |
| `graph_dependencies`, `graph_dependency_coverage` | source path, raw targets | `released_links` for governed owned source reads. Keyed unowned source reads keep their release check | batch 4 after both paths are audited |
| `link_candidate` (D7) | candidate path | `released_links`: only released candidates rank | batch 4 if the rank proof passes |
| `inbound_links`, `inbound_sources` | source path, link line, stem | `released_inbound` for owned sources and stems. The table’s trusted view serves the keyed unowned and writer checks | batch 4 after both paths are audited |
| `pages` (lexical) | path, title, metadata | `named_pages` and `released_pages` | batch 5 |
| `wikilink_keys` | path, name keys | the link resolver reads keys. If the rank proof passes, these keys supply `link_candidate` rows | batch 5 |
| `semantic_units`, `unit_row_keys`, `unit_revisions` | `parent_path`, unit text, row keys | `released_units` | batch 5 |

**How batch 4 reads its tables.** A reader that serves a restricted caller takes one of three shapes. It reads a governed view. Or it cuts a trusted source with the predicates of `graph_released.Released` before any limit or count; those predicates test membership in `released_edges`, `released_nodes` and `released_pages`, so a column that no governed view exposes (an edge's relation, a node's `text`) is still served. Or it reads a trusted source and checks each row's pages (`egress.full_release_among`) before it counts: `unit_edges.relationship_page`, which `read_memory` calls, and `referrer_review.pages` with `owner=False`. A row that reaches a path outside the store is decided by each member the store holds; a member outside the store keeps its reader's release check (D6). The writers, the projector, rollback, graph proof and maintenance, and the owner's reads use the trusted source of each table. A writer that reads for a restricted caller keeps the per-row view check that it already makes (`unit_edges._write_visible_edges`). The relationship, referrer-review and block-name tables have no governed view: a restricted reader added later reads them in the third shape, or the batch that adds it adds a view.

**Excluded entries.** `vault_store/store_guard.py` classifies these tables and gives each exclusion a reason.

- Unit aliases and anchor requests (`store_unit_aliases`, `store_unit_anchor_requests`) hold a unit ref or id and no path. A reader reaches the unit through `store_unit_ids`, which `released_units` governs.
- Binary and manifest tables (`store_binaries`, `store_manifest`) hold path, hash and size and no text. `children()`, `page_paths()` and the byte chokepoint read them on trusted views, and the per-path chain decides an artifact that a caller names.
- The derivation queue (`store_derivation_queue`) holds a path, an operation and the id that the waiting page claims, and no text. The id only picks pages whose bytes a trusted view gives, and a caller's identity resolution filters their owners in egress, as for identities.
- Held edits (`store_held`) hold the body of an outside edit. `vault_store/held.py`, the importer and the projector read them on trusted views.
- Builder and writer bookkeeping holds a path or operation and no text. It covers `store_audit`, `store_projection_queue`, `graph_dependency_pass` (path and link names) and `catalogue_changes`, the lexical change journal (`create_change_journal` in `lexstore.py`, created in the store file by `adopt_change_journal` in `vault_store/rederive.py`). Trusted views read them.
- The FTS tables (`fts`, `title_fts`, `tri`, `unit_fts`, `name_mention_fts`) hold indexed text. FTS5's own shadow reads look exactly like direct reads in the probe.
- `graph_name_mention_pass` and `graph_name_mention_pass_entities` track name walks. The builder reads them. A status read looks up a walk by an Entity path or name the caller already holds.
- `graph_meta` names no page.
- Records tables (`items`, `item_versions`, `projection_state`, `held_candidates`, `collection_manifests` and the rest, each named in the registry) keep their rows on the collection governance layer (Non-Goals).

**Sidecar files this change does not guard.** Each of these is a separate SQLite file that no authorizer guards. From batch 5 the readers of the embedding sidecar and the working-set index, and activation's map over the context catalogue, take the page cut (below); the others keep today's reader-side filter:

- the embedding sidecar (`.embeddings.sqlite`: `chunks`, `semantic_unit_vectors`, `store_page_vectors`);
- the working-set index (`.working-set.sqlite`: `anchors`, `anchor_links`, `page_names`) and the heat store (`.working-set-heat.sqlite`);
- the context catalogue (`.context-catalogue.sqlite`);
- claims, the dreamer store, the sensed model, entity evidence and intake titles;
- the deferred-index queues.

**How a sidecar reader gets page levels.** A sidecar reader takes the request's page cut. The admitted view reads the cut once for each request and floor, with one statement over `released_pages` or `named_pages`. The cut is a set of paths and its digest. A bounded process memo keeps it, and a later request reuses it while every input it was read from is unchanged: the store file's process-local identity, the store instance, its revision and set-up time, its scope-set pass count, the policy epoch, the caller's scope-set levels and overrides, and the caller terms that the stale route decides from (audience, purpose, connector denials and grants). This is the memo rule of this design: its key covers every input that it reads. A reader that serves text or ranks passages or anchors takes `released_pages`; `find` admission and its ranking lanes take `named_pages` (D8). An unfiltered caller takes no cut. The embedding index, the working-set index and activation's map over the context catalogue apply the cut inside their own read methods, before any top-k, count or ranking statistic. A path that the store does not own keeps its reader's release check. While admission rows are behind, or the caller's view withholds every page at once, the reader keeps its current filter. The cut and the vector stamp check read the same request snapshot. A sidecar connection gets no inner views, no binding and no authorizer, because its readers rank in numpy and in process caches. A registry for each sidecar file classifies each of its tables as `cut at <floor>` or `excluded: <reason>`, and the schema walk fails on a table with no entry. With no authorizer, the canary run, not the schema walk, catches a new sidecar reader that skips the cut. The overlap advisory (`corpus_aware.search_many`) names pages in a write's reply, so the advisory that `add` and `note` run in the request takes the `released_pages` cut before its top-n. The deferred write-advisory result runs in a server-owned drain with no request, so it has no cut; it decides each path when the result is read. That its withheld candidates can still take top-n slots is old debt. ATTACH stays denied. `page_names` keeps vault-wide name ambiguity on purpose (Deliberate differences), and the guard decides each path that it returns.

**When a restricted reader keeps its per-path filter.** A restricted reader keeps today's per-path filter, and takes no cut or governed view, in three cases: while admission rows are behind (`governed_views.admission_rows_behind`), when the caller's view withholds every page at once (`governed_views.decides_by_page` refuses), and while a writer is bound, whose collection views decide its reads (`graph_released.governed_reads` and `egress.release_basis`). Each case answers as the reader did before this change.

**The `StoreSnapshot` methods split by use** (`vault_store/read.py`, class `StoreSnapshot`):

- Existence and integrity checks read a trusted view. They are `children()` for the write-path collision and spelling check (`_stored_folder_keys` and `_respell_in_store` in `vault.py`; `sibling_names` in `path_variants.py`) and `page_paths()` for store-or-disk routing (`served_lookup`) and the inbound walk (`inbound_links` in `vault_store/targets.py`). They return no page content to a caller. The write-path checks keep one existence signal on purpose (see Deliberate differences).
- `pages` and `index_folder_counts` read a trusted view. Their callers are mostly writers, maintenance jobs and index builders, which need every page: a restricted writer that moved or deleted a folder from a filtered list would leave its withheld pages behind. `read.listing` (`vault_store/read.py`, called from `reserved_paths._stored_tree`) reads a trusted view for the same reason: it serves the generic tree, which directory delete, trash recovery, lifecycle and companion code walk, and `list_directory` decides each page of that tree that the store holds from the caller's `released_pages` cut. The directory reader's `_stored_entries` (`vault_store/directory.py`) reads a trusted view for each of its callers: the adoption census and the case-folded path resolution in egress decide over every page, and overview decides each stored page from the caller's `released_pages` cut before it counts. Both listings hold one request snapshot for the cut, and keep their release filter for a path that the store does not own and wherever no cut applies (admission rows behind, a view that withholds every page). Each decides a folder from the pages it releases, so a folder that holds only withheld pages is absent from its tree and its totals, and its missing-folder answer stays `NOT_FOUND`.

The generated listings are pages that writers keep: the top `index.md`, `log.md` and the `index.md` of Sources, Notes and Entities. A restricted caller whose scopes grant one reads it without the entries that name a page it may not read, and with counts of its released pages only (task 6.2). An entry is a `log.md` section or an index's list item. Its names are its wikilinks, its inline-code spans (writers put a page's path in backticks in recent activity, and `log.md` escapes its body's wikilinks that way) and a log entry's heading path. The artifact gate decides each name, with the caller's `released_pages` cut deciding each page that the store holds. A name that answers to no page withholds its entry too, so a page that moved or went keeps no old name, and other inline code only thins the restricted text. An item that links or writes out the path of a folder holding no released page is omitted, as `adopt` wrote imported folders as plain text before it put them in backticks. A Notes heading that no registry entry owns keeps its title and reads 0: it is the owner's section title, and no folder decides it. The counts are taken again over the released pages with the rewriters that keep the stored counts, any row with no released page reading 0. A caller that the store releases every page to reads the stored listing unchanged. A filtering caller gets the rewritten text with a hash of that text, so it cannot write the owner's text back over the stored listing. File mode keeps the stored text: it has no page cut, and D15 retires it.
- `page_bodies_before` stays on a trusted view. Its callers present each page through per-page presentation.

The byte chokepoint reads one named path through a trusted view.

**A rename's link repair.** A move keeps the old link text in each linking page that a reader at the release floor can read while it may not read the moved page at its new path, so the new name reaches no such reader (task 6.3, `governance/name_disclosure.py`). The old text is a label that the reader already holds, and the link still reaches the moved page through its lineage; an opaque target would show nothing readable to the owner. A generated listing still takes the new name, because its restricted read omits the entry (task 6.2).

**Rollout.**

1. CI runs the authorizer in record mode over the registered-read run, from batch 2. Any protected read outside a governed or trusted view fails the build, so every read names its source. The record-mode allowance lists the reads that name none yet. The readers that still owe a governed view are the batches' tasks, not that allowance. The schema-walk check fails the build when a table of the store file has no registry entry.
2. Production denies a table family once its last reader has converted.

The authorizer does not stop deliberate bypass by in-process code.

### D10. Limits and cuts

A row limit counts released rows only, because it applies after the join. When a time deadline cuts a filtering caller's read, the read refuses with a retry outcome. It does not serve a partial result. So the served content never depends on withheld rows. The refusal tells the caller to retry once and, if it refuses again, to narrow the read with a lower `limit`, `depth` or `max_nodes`. Whether a deadline cuts a read can depend on how many rows the read scans, withheld rows included. That is a coarse channel, like timing, and this change does not close it.

### D11. The backstop stays scalar

The terminal postfilter keeps `_decide_path` for each path that a result names. Its cost is bounded by the result size. It does not depend on stored scope sets.

### D12. New work is store-only

Governed views exist only in store mode. File mode keeps its frozen function route. Task 8.1 of `make-vault-store-canonical`, at D15 step 2, deletes it. Open question 1 decided this.

## Invariants

1. Every answer comes from the currency proof (D3), the stale route or a named exception (D4). A stale row never answers, and a page without an answering row is absent for a filtering caller.
2. Unresolved membership, a blocked admitted view, an unbound connection or a page in the pending lineage set never releases a row to a filtering caller.
3. A container child is a named exception. `_decide_path` releases it only while its bound parent is at `LEVEL_FULL` and still has the bound hash (`container_parent_allows` in `egress.py`). Once container children get a stored row (D4), the governed views name the same join on the parent's level in the admitted view as the mechanism.
4. A converted reader reads page-bearing derived tables only through governed views. Every other read of a protected table goes through a trusted view, under the rules of Trusted access (D9).
5. No caller verdict is stored. An in-process memo is allowed only when its key covers every input that it reads. Today that means `_DECISION_MEMO`, the kept decisions of D14 of `make-vault-store-canonical`, `admission_memo`, the admitted statistics and D13's map.

## Deliberate differences

Each difference follows from "withheld pages are absent". The owner decided this rule on 2026-11-30 (open question 2). An unfenced owner sees none. A fenced owner is a filtering caller and sees the same effects.

- **Candidate slots.** `find` draws its pool from `named_pages`, so withheld pages stop using candidate slots (`_OVERFETCH_CAP` and `pool_limit` in `egress.py`). A restricted caller can get more visible hits, never a hidden one, and can lose a hit that matched only through a withheld child (the next item).
- **Match through a withheld child.** In store mode, a page that the caller may see and that matched a search only through the text of a withheld child no longer ranks. An example is a video whose only match is its withheld scene frame. The answer equals the answer with the withheld pages deleted (D8). The page also stops leaking that the withheld child matched. File mode keeps its route.
- **Deadline cut.** A restricted read cut by a deadline refuses with a retry outcome and does not serve a partial result.
- **Pending derivation.** A page whose derivation is pending is absent for filtering callers until it is derived.
- **Re-derivation window.** After a release upgrade or a policy-document edit, an inheriting page is absent for filtering callers until the scope-set pass re-derives its row. Under a policy with a sensitivity selector, either one makes every page absent until the pass completes. A page derived while the policy was blocked stays absent after recovery until the pass derives it. After a source edit, its parts and frames are absent. A grant that a session holds, the purpose and audience that a caller presents, and a tombstone open no window.
- **Unresolved window.** A page whose access cannot be resolved for a moment stays absent for a filtering caller for up to ten minutes (D2). Today the per-path chain recovers on the next request. A cause that does not clear, such as a kernel error for that page, keeps it absent until the page changes or the epoch moves, and the log names the page at each try.

Four cases stay exceptions to "as if absent", as they are today. They are not among the six effects:

- bridges, which disclose an L4 abstraction of withheld sources;
- pending identity duplicates (`pending_identity_candidates` in `egress.py`);
- name-mention ambiguity;
- the write-path checks. The collision, spelling and folder-steering checks (`_split_spelling` and `children()` in `_respell_in_store`, `vault.py`; `sibling_names` in `path_variants.py`) see withheld pages. A write to a spelling that a withheld page holds either lands at that spelling, through folder steering (`_steered_folder` in `vault.py`), or is refused for a leaf collision. That is an existence signal that the change keeps on purpose, because a store must not hold two case variants.

The generated listings take one more deliberate exception, in the other direction: a restricted listing omits more than the deleted-pages answer would. It omits an entry that names no page, such as an entry for a moved page. It omits an entry that names a folder holding only withheld pages. It omits a `log.md` entry for a withheld page. A listing entry is free text that the store cannot tie to a released page. An append-only log keeps entries that deleting a page would not remove. So the restricted listing errs toward leaving such entries out.

## Parity proof

1. **Equality check.** Run it on a small generated vault for each drill caller layout and each registered read that has an argument generator. Compare the read with the same read after removing the caller's withheld pages. Use the scalar release decision to identify those pages and check the fixture's known permissions. Normalise revisions, cursors, receipts and timestamps first. Each remaining difference must map to a named difference or exception, or be fixed.
2. **Canary run.** Run every registered read, enumerated from the registry, under a filtering caller. It fails on any canary path, title or count. A new read joins it with no test of its own. The equality check also needs the read's argument generator.
3. **Authorizer** in record mode over the same run, and the schema-walk check of D9 over a migrated store.
4. **Old against new,** for each converted reader, recorded in its pull request.
5. **Staleness and fail-closed cases,** one each:
   - page commit, parent change, policy-document edit and release upgrade;
   - under a sensitivity policy, a parent's class rises with no byte change, and its part is absent until the pass re-derives it;
   - a filtering writer's write-path existence check sees a withheld page, as today, and a case-variant sibling is refused;
   - a conflicted policy, an inheriting frame during a pass, a page in pending lineage, a detached Records command and an inbound title link;
   - sensitivity publication and pending lineage;
   - session grant and tombstone;
   - a RAW-marked page gets no row and is released only through its named exception;
   - blocked policy and its recovery, a fail-closed access file (the recall-exclusion function excludes every path and no row changes), unresolved principal, unresolved membership and unbound worker (the view predicate raises an error);
   - migration, rollback and git revert.

The pull request tier runs these checks when their test modules change. The merge queue runs the core shards for code changes. A pull request that changes a file under `.github/workflows/` lands without a queue run (`scripts/merge_queue.py`, `WORKFLOWS`). Its core shards first run on `main`, after it merges: `scripts/release_evidence.py` (`full_dispatch_refusal`) refuses a Full dispatch off `main` and the `queue` input off a `merge-queue/` branch. So a workflow change stays out of a pull request that changes product code. The main and Full tiers retain the complete checks.

## Scale budget

The change keeps the declared store-load budgets (`store-load-drill` and its four bars in `src/evermatter/request_latency_contract.json`). The load target is 20,000 pages, 120,000 edges and a hub with 10,000 inbound links.

| Bar | Budget | States |
|---|---|---|
| Owner, first request | 300 ms | cold service |
| Caller, first request | 2 s | cold service; first after policy change |
| Caller, later requests | 1 s | first after commit; registry pass; warm |
| Warm-up | 30 s | cold service |

- **Owner.** An unfiltered caller does no filtering.
- **Stale route and named exceptions.** Each is today's route doing today's work. A page that is absent costs less to read than a released one. So "first after policy change", the pass after an upgrade and the registry pass stay where they are today. This is unverified. The drill dispatch of each batch proves it.
- **Per request.** One decision for each distinct scope set, plus the named exceptions, which are memoized.
- **Per row.** SQL index probes. Python runs only for rows on the stale route and for named exceptions, and after the first touch those are memo lookups. A reader that filters recall exclusion also calls the recall-exclusion function for each candidate path, as today's `indexable_filter` (`access.py`) is called.
- **Writes.** One membership evaluation for each derived page. A pass costs one for each page, on the store thread and outside the warm-up. A release upgrade or a policy-document edit starts a pass. Each sweep of the retry evaluates every `unresolved` row again, including the frames of a removed parent. A session grant, the purpose and audience that a caller presents, and a tombstone start none.
- **Statement count.** One statement reads a hub's admitted owned rows. Eligible unowned sources and failed intents keep their separate admission decisions.

## What it deletes

In store mode, as each family converts:

- the loop of `_stored_admission_many` (`egress.py`) for converted readers;
- store mode's per-page decisions behind the published verdicts, for `find` admission, its semantic-unit lane and activation's carry (`_published_verdicts` and `_publish_verdicts` in `lexstore.py`). In store mode these readers take their admission from the page cut and publish no verdict. Nothing in store mode reads the published verdicts: the projection-lag proof (`view_lag`) runs only for a managed reader, and a store-mode request is not one (`find._managed_reader`), because its rows are current at the request's snapshot. File mode's frozen route keeps publishing and deciding each row until D15 step 2;
- if the D7 rank proof passes, in `GraphView`: `_kept_many` (`epistemic_graph.py`), the store branches of `target_changes` and `_withheld_name_keys`, the restricted `_derive` (`epistemic_graph.py`) and the homonym cache (`_HOMONYM_PATHS` in `epistemic_graph.py`);
- the visibility loop of `_select_inbound_wikilinks` for sources that `released_inbound` already governs.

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
- **A reader computes the request's epoch another way.** A request takes its epoch only from `scope_sets.current_basis(root).epoch`, over the resolved root. D13's header spells the root as given, so an epoch built from it would fail check 2 for every row on a symlinked or relative root.
- **Collection layers swell the named exceptions.** The measurement gate of batch 1 catches this.
- **A new table lands in the store file with no registry entry.** The schema-walk check fails CI.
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
- **CI catches a skipped relation.** CI fails on any protected-table read outside a governed or trusted view, on any table of the store file that has no registry entry, and on any canary leak, across all registered reads.
- **Production defence in depth.** A fully converted family is refused outside governed and trusted views, and the scalar terminal check re-decides every path that a result names.
- **Budgets.** The declared store-load budgets are expected to stay met (task 5.4 confirms them), because the stale route and the named exceptions are today's work, and an absent row costs less to read.

**It does not claim**

- That the authorizer stops deliberate bypass, or covers the FTS tables, the byte chokepoint or Python caches (the resident resolver, catalogue rows and the working-set index).
- That an authorizer guards the sidecar files of D9. From batch 5 the readers of the embedding sidecar and the working-set index, and activation's map over the context catalogue, take the page cut; the other sidecar files keep today's reader-side filter.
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
2. **Admitted view, binding, governed page views, the authorizer in CI record mode, and the equality and canary checks.** It also gives a governed or trusted source to every read of the batch-2 tables that the registered-read run reaches, and to the reads beyond it that review found. Before production denies a family, task 4.3 audits every read of its tables in the code. The page listings that serve a caller keep their per-path filter until task 6.4. Risk: disclosure. Revert: git revert.
3. **D7, equivalence proof first.** Risk: stored data. Revert: git revert. If the equivalence fails, batch 4 keeps homonym-group re-resolution.
4. **Every reader of the graph and inbound families,** then production deny for those families, then the deletions. The readers are `neighbors_for`, `graph_context`, relation participants, `read_connections`, `relation_census`, `topic_brief`, `unit_embeds`, `unit_moves`, `epistemic_dimensions`, `dreamer_families`, the viewer map, `list_inbound_links` and the move-or-delete inbound check. Risk: disclosure. Revert: git revert.
5. **Admission for `find`, `ask_memory`, the working set and activation (D8).** It also adds each sidecar file that its readers use to the schema-walk check, with that file's registry, and gives its readers the page cut (D9). Risk: recall behaviour. Revert: git revert. It depends only on batch 2.

## Working with the sensitivity change

The sensitivity change lives on its own branch and changes different requirements.

- Its derivation publication re-derives the scope-set row of each page whose `effective` value it publishes, in that transaction. The row records the generation. It also adds the scope children (parts and frames) of those pages to `scope_set_queue` in that transaction, so a parent's class change with no byte change reaches them.
- Its facts that name no path, such as counts and link names, come from the governed views instead of separate checks.
- "Class" names two things in the code: a scope set (this change) and a detector class (a scope selector). This change writes "scope set" for the first.

## Open Questions

The decisions below set the scope of the conversion and the upgrade behaviour.

1. **Store-only graph and curation features. Decided: yes.** New graph and curation features ship for store-mode vaults only. A file-mode vault answers that the feature needs store mode. File-mode vaults include any vault not yet migrated, and a Windows vault until native acceptance. No batch pays for file-mode parity.
2. **Withheld pages are absent as the single rule. Decided: yes (2026-11-30).** "Withheld pages are absent" is the only rule. It has six effects that a restricted caller can see:
   - `find` returns more visible hits.
   - In store mode, a page that the caller may see and that matched a search only through the text of a withheld child no longer ranks, such as a video whose only match is its withheld scene frame. The answer equals the answer with the withheld pages deleted, and it no longer leaks that the withheld child matched.
   - A read that a deadline cuts refuses and says to retry or narrow.
   - A page whose derivation is pending stays absent until it is derived. That is normally under a second, which is unverified at the load target.
   - After a release upgrade, a policy-document edit (scopes, rules or grants) or a source edit, inheriting pages stay absent until the scope-set pass re-derives them. Under a policy with a sensitivity selector, a release upgrade or a policy-document edit makes every page absent for filtering callers until the pass completes. A page derived while the policy was blocked stays absent after recovery until the pass derives it. A session grant, the purpose and audience that a caller presents, and a tombstone cause no such window.
   - A page whose access cannot be resolved for a moment stays absent for a filtering caller for up to ten minutes. Today the per-path chain recovers on the next request.

   An unfenced owner sees none of these. A fenced owner is a filtering caller and sees the same effects.

   After the decision, review clarified that a fenced owner is a filtering caller, and that a release upgrade under a sensitivity selector opens the same window as a policy-document edit. Both were reported to the owner on 2026-11-30. The effect of a match through a withheld child follows from the same rule. It is a consequence of the 2026-11-30 decision, not a new owner decision.

3. **Absence after a release upgrade. Decided: accept the window.** Keep the release version in the epoch. Each upgrade starts the background pass, and the affected pages stay absent until the pass re-derives them.

Three points are decided and open to objection:

- Records rows stay on the collection governance layer, and collection-view pages join later (D4).
- The epoch includes the release version, so each upgrade runs one background pass.
- The authorizer runs in CI record mode first, then denies in production one family at a time.
