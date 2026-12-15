## Context

Checked against the worktree code of this branch. Paths are under `src/evermatter/`.

A deployment with no context-fit configuration (`EVERMATTER_CONTEXT_FIT_CONFIG` unset) decides no pages for a provider audience in its activations, and the cost that this change removes is the owner's own decisions. Under an API placement, `context_fit.py` also decides each candidate for a provider and sends it to an external model. Under an empty policy that decision records no row, so the owner's row can be the only record of the page sent. This change therefore keeps every row under an API placement (D1b).

Terms, each with one meaning:

- **Empty policy:** the policy object with no rules and no scopes. Its fingerprint is `missing` and it is never blocked (`policy.empty`).
- **Receipt-ordinary path:** a path that the per-path predicate `_receipt_ordinary_path` accepts (D1). It is not RAW-marked, not in a payload tree, not in a collection layer (`ownership.relevant`), and not read under a bound writer. Its file type does not matter.
- **Full release:** an outcome of `released` whose decision is at `DISCLOSURE_MAX`.
- **Decided principal:** the principal that a recorder decides a page for. Every recorder passes it as `who` (or `principal`) to `_decide_path`, and `_outcome_for_decision` receives its `audience_id` today. It is not always the request's caller. Inside an owner's request, `context_fit.py` builds a non-owner `RequestPrincipal(config.provider_audience, surface="provider")`. Then `CallerView.current(root, principal=provider, ...)` (`context_task.py`) and `project_source(..., provider=provider)` (`context_fit.py`) decide for it, through `restricted_release_filter` and `release_walk_filter`. Under an empty policy, `release_walk_filter` sends the provider's ordinary candidates to `content_ok`, not to `_verdict`, so no row records them.
- **Unrestricted principal:** a decided principal for which `caller_restricted(vault_root, principal=who)` (`governance/egress.py`) is false: nothing, RAW included, can be withheld from it. The principal, its RAW authority and the connector ceiling decide it. It loads no policy and reads no collection ownership. A decision with no bound principal (`None`) is restricted.
- **Whole-vault skip:** the test in `_outcome_for_decision` today: `decision is not None and _file_policy_empty(vault_root, policy) and not raw_protection.marked(rel_path)`. It drops withheld rows too. This change leaves it as it is. What it drops today, precisely: under an empty policy, in a vault whose collection store routes no path, every decided path except these. A RAW-marked path keeps its row, because the test excludes it. Under a bound writer, `_file_policy_empty` is false for a caller that RAW or a connector ceiling restricts, so that caller keeps its rows. That caller is the request's own (`effective_principal()`), because `_outcome_for_decision` passes no principal to it. A decision of `None` keeps its row. A vault whose store routes a path is outside it.

`_file_policy_empty` is true only when the policy is empty and the collection store routes no path (and, under a bound writer, the caller is unrestricted). Once the store routes any path it is false for the whole vault. Every recorder that passes no hash then falls through to `_held_fast_evidence` and `_receipt_bytes`, which read and hash the page, or the whole binary. The class route does not read bytes, but it still builds and appends a row for each path.

## Goals / Non-Goals

**Goals:**

- Under an empty policy, in a vault whose collection store routes at least one path and a deployment with no API placement, a full release of a receipt-ordinary path to an unrestricted decided principal writes no row and reads no bytes for one, for every recorder that can record a `released` outcome.
- The result is the same on a cold request and on a warm request.
- The admitted set and every served unit's verdict stay as they are.
- A collection-layer, RAW-marked, payload-tree or bound-writer path, a withheld row, an unavailable read and every row for a restricted principal record exactly as today.

**Non-Goals:**

- No change to any verdict, release level or collection-store decision.
- No published or kept verdict for an owner (see the rejected alternatives).
- No new stored state.

## Decisions

### D1. One path predicate, and the skip lives in `_outcome_for_decision`

Add `_receipt_ordinary_path(vault_root, rel_path)` in `governance/egress.py`. It returns true when the path is not RAW-marked, not in a payload tree, not `ownership.relevant`, and `bound_writer(vault_root)` is `None`. It reads the path and the process state alone: no cache, no store revision and no page bytes.

`_page_local_path` answers a different question: whether a verdict can be published as the page's own. It also refuses non-Markdown files, because a binary is classified from its companions, and it can open a page for a withheld verdict. Those two refusals are right for publishing a verdict and wrong for a receipt. A receipt row needs no companion, and a Markdown-only rule would keep reading every ordinary binary in full. So `_page_local_path` calls `_receipt_ordinary_path` for the four shared tests and adds its Markdown and withheld-page tests. The four tests then live once.

The skip condition in `_outcome_for_decision` becomes true when either test below holds. The function tests them in this order:

1. A full release of an ordinary path to an unrestricted decided principal: `outcome == "released"`, `decision is not None`, `decision.level == DISCLOSURE_MAX`, `policy.empty`, `_receipt_ordinary_path(vault_root, rel_path)`, a principal is bound, no API placement (D1b) and the decided principal is unrestricted (D1a), in that order, cheapest first.
2. Today's whole-vault skip, unchanged, including its RAW clause. The function evaluates it only when test 1 is false.

The principal test goes last, not directly after the outcome, `None` and level tests, because it is not a constant-time test. `caller_restricted` reads the connector ceiling from a request-memoized snapshot and the principal's RAW authority. `has_unrestricted_access` then calls `_authority`, which opens an authorization-session read connection and reads custody and session rows (SQLite) for a principal bound to such a session. It loads no policy and reads no ownership. Placed last, the test runs only for a path that would otherwise skip, and D1a runs it once per principal. A restricted principal fails it and keeps the row, as for a connector ceiling.

The order also matters for the whole-vault skip. It calls `_file_policy_empty`, which calls `ownership.routes_no_path`. Outside an enclosing ownership read scope, that call opens a new scope and resolves ownership again on every call. Test 1 reads the path and the process state alone, so an ordinary full release returns before that resolution, on every route.

The function returns before `_claim_path_outcome` when either test holds. Two helpers hold them. `_unrestricted_full_release(vault_root, rel_path, *, decision, policy, outcome, principal)` is test 1 alone: the cheap per-path condition, which reads no ownership. `_receipt_row_skipped(...)`, with the same arguments, is test 1 or test 2, and `_outcome_for_decision` calls it.

Only a full release to an unrestricted decided principal skips. A restricted principal keeps every row, because RAW authority or a non-owner audience can make its full release differ from the owner's. A withheld row records a refusal by a content floor: a connector ceiling, a refused container parent, or a registry or pack-state refusal. `_decide_path` returns `Decision(DISCLOSURE_MIN)` for each, and none depends on the policy, so an empty policy does not make that row unneeded. The unavailable read (`decision is None`) also records, so a refusal and an unknown stay visible. An outcome other than `released` (`release_authorized`, for one) records as before.

There is no `admission_only` flag. Every recorder gets the rule for an unrestricted principal, because a full-release row that no rule can need is as unneeded for a guard or a packet as for an admission.

### D1a. Who is decided for, and what the test costs

`_outcome_for_decision` today receives `audience: str`, the decided principal's `audience_id`, and no principal. All 21 call sites pass `who.audience_id` (or `principal.audience_id`, or `self.who.audience_id`) from a `RequestPrincipal` that they already hold. This change adds one keyword parameter, `principal: RequestPrincipal | None = None`, and each of the 21 sites passes the same object whose `audience_id` it passes. `_receipt_row_skipped` takes it too. The restriction test is:

`principal is not None and not caller_restricted(vault_root, principal=principal)`

`caller_restricted` already takes `principal` as a keyword. With `principal=None` it falls back to `current_principal()` and then to a connector-ceiling test of `effective_principal()`, which can read an unbound caller as unrestricted. So the helper never passes `None` through: a `None` principal is restricted and keeps the row. The same warning stands in `_file_policy_empty` (`governance/egress.py`, the comment on its bound-writer clause). The helper never calls `current_principal()` either: inside an owner's request that names the owner, which is the wrong principal for a provider's row. The default `None` makes a call site that forgets the argument keep its row, so the omission costs a saving and never a row. Every call site passes a principal, so a decision with no bound principal does not occur in production; the parameter default treats `None` as restricted, and a unit-level call proves that default.

Each recorder passes the principal it decided for. In a provider's decision inside an owner's request, that is the provider's principal. `caller_restricted(vault_root, principal=provider)` is true, since `raw_protection.is_owner` is false for a provider audience, so every row that decides for the provider records as today. The new rule drops rows only for a principal that nothing can restrict, in practice the unrestricted owner.

`emit_boundary_receipt` keys on the collector and the request's caller: it appends when `collector.outcomes` is not empty or `caller_restricted(collector.vault_root)` holds, with no principal passed. It reads no decided principal. A provider is decided for only under an API placement, where no row skips (D1b), so the boundary receipt of such a request records as today. For an owner-only request, the owner's skipped rows add none.

**Cost.** The restriction answer is computed once per collector per principal. The memo lives in `_unrestricted_full_release`, on `DisclosureCollector` (`governance/egress.py`), the one object that spans a disclosure boundary, and that function reads and writes it: a new field `restricted_by_principal: dict[RequestPrincipal, bool]`. `RequestPrincipal` is a frozen dataclass, so it keys the dict whole. Two principals with one audience but a different session, purpose or read view do not share an answer. A boundary's collector ends with the boundary, so nothing outlives the request. A RAW authority that lapses inside one boundary is read as it stood at the first ask. The content decisions of that request were made as of their own checks, so this adds no new reach.

**Failure.** Receipt recording never raises. The restriction test runs inside `try`. Any exception means "restricted": the row records as today. That covers `request_budget.ReadBudgetExhausted` (a `BaseException`, which `except Exception` does not catch) and the `OSError` and `sqlite3.Error` of the session read. The module already does this where a receipt side read must not refuse a commit (`except (Exception, request_budget.ReadBudgetExhausted)`, `governance/egress.py`). The memo stores the failure as `True` (restricted). A failed session read otherwise reopens SQLite for each later path and, on a spent budget, raises `ReadBudgetExhausted` again for each of them. A budget that is truly spent stops the request at its next checkpoint, as before. The failure lives as long as the collector, which is the request: the next request asks again.

### D1b. An API placement keeps every row

When a context-fit or method-fit configuration (`EVERMATTER_CONTEXT_FIT_CONFIG`, `EVERMATTER_METHOD_FIT_CONFIG`) selects the `api` placement, test 1 is false and every row records as today. Under that placement the deployment sends candidate pages, or the descriptions read from them, to an external model. The provider's own decision of an ordinary candidate goes to `content_ok` in `release_walk_filter`, not to `_verdict`. `quick_page_visible`, `_release_level_for_markdown_snapshot` and `release_level_for` return before they record under an empty policy. So the owner's row may be the only record of a page sent to the external model.

`_api_placement(vault_root)` reads each configuration through `context_fit.configured`, the loader that the judgment itself uses, and tests `placement == "api"`. The schema fixes the placement to the closed set `local` and `api`. A configuration that cannot be read counts as `api`, so the rows record. `_unrestricted_full_release` asks it after the per-path tests and before the restriction test, and stores the answer on `DisclosureCollector.api_placement`, so it reads each configuration file once per boundary. With no collector it asks on each call.

The method-fit configuration is included because `select_methods` reads its carriers' descriptions through the same provider release and sends them to the same kind of external model.

### D2. The recorders that reach it

Each recorder below calls `_outcome_for_decision` and gets the rule from D1. Its only edit is to pass the decided principal that it already holds (D1a). Two groups differ by whether the call passes a content hash. `release_level_for`, `_annotate_page` and `_release_level_for_path_only_snapshot` get no saving from this change (see the notes after the lists).

The request-level test runs five owner requests: `activate_context`, `ask_memory`, `list_directory`, `connect_memory` `graph-context` and `schema_memory` `census`. It records the recorder that each one reaches, and the first CI run's list pins those names (task 1.4). The other recorders below are covered by the shared helper in D1, which every one of them calls, and not by a request-level test in this change. They are `guard_referents`, `_PacketRelease.decide`, `_ArtifactReferenceGate._permits` and `annotate_dataset`. A defect in one of their call sites, such as a missing principal, keeps a row and costs a saving, never a row (D1a).

No hash. The call falls through to `_held_fast_evidence` and `_receipt_bytes` today:

- `annotate_hits`, in its `releasable` recorder, records released and withheld outcomes per hit.
- `guard_graph_context` and `guard_referents` record an outcome per candidate path.
- `_PacketRelease.decide` records when `record == "all"`, or when the outcome is withheld.
- `filter_withheld_entries`, in its `_permitted` recorder, records an outcome per vault item it names.
- `_ArtifactReferenceGate._permits` records an outcome per referenced path when no release function is set.
- `release_walk_filter`, in `_verdict`, records an outcome for each walked path.
- `annotate_dataset` records an outcome per dataset path.
- `_unplaced` always passes `decision=None`, so it records as today.

`_release_level_for_path_only_snapshot` saves nothing and is not in this list: its callers pass `receipt_decision` `"withheld"` (`get_page.py`, `commands.py`) or `"release_authorized"` (`record_governance.py`, through `release_level_for_file`), so it never records a `released` outcome. Its computed branch returns `DISCLOSURE_MAX` at `if policy.empty`, before it records.

A hash. The call reads no bytes in `_outcome_for_decision`, and it still appends a row today, so the rule drops that row:

- `annotate_projected_hits` passes the hit's snapshot hash for a released and for a withheld outcome.
- `_stored_admission_many(record_outcomes=True)`, called Route 3 below.

Route 3 is unchanged. `_stored_admission_many(record_outcomes=True)` keeps its evidence read and bridge resolution before it calls `_outcome_for_decision`, as on main. No request reaches it (task 1.4 CI evidence), so an early skip there would have no effect. If a request does reach it, its full-release rows go through the shared rule and are dropped like any other.

`release_level_for` and `_annotate_page` already skip per path, and this change saves no row in either. Under an empty policy each returns before it records when `_file_policy_empty(vault_root, policy, rel_path=rel_path)` is true: `release_level_for` returns `DISCLOSURE_MAX`, and `_annotate_page` returns the page as written. That holds for every path outside a collection layer. A collection-layer path still records in both, and the new predicate refuses it too, so the two functions behave as today. The new predicate must not replace their test. It also adds no per-path call to them. Their test is `policy.empty and ownership.owned(vault_root, rel_path) is None`. The new predicate uses `ownership.relevant` instead:

- `ownership.relevant(path)` reads the path alone. It is true for every path in or under a profile's placement-layer folder, and for `None`. It uses no store state.
- `ownership.owned(root, path)` returns `None` at once when `relevant` is false. Otherwise it resolves the collection declarations (`current(root).owner(...)`) and returns the entry that owns the path. It is `None` for a layer path that no declaration owns, and it needs a store read that can fail: its callers catch `CollectionStoreError`.

So `relevant` covers every layer path that `owned` can be `None` for: a layer file page that no declaration owns now, which can become owned with no byte change, and any layer path while that store read fails. The receipt rule needs the path-only answer so that it depends on no cache, no store state and no warmth. Merging the two would either make `release_level_for` skip rows for layer pages that the store later claims, or make the receipt rule depend on a store read. Keep them apart.

### D3. What stays as it is

- **A withheld row.** It records as today, whatever the path, because the skip is for a full release only.
- **A restricted principal.** Every row records as today, full releases included. A provider that an owner's request decides for is one.
- **A decision of `None`.** The unavailable read is not skipped. It keeps its visible withheld row.
- **Collection-layer, RAW-marked and payload-tree paths, and a path under a bound writer.** `_receipt_ordinary_path` refuses each, so each records exactly as today.
- **Every decision.** The rule changes no verdict, only whether a full-release row is written and whether bytes are read for it.
- **A non-empty policy.** The first policy file makes `policy.empty` false, so the next request records every path as before. No state carries over.
- **Rows written outside `_outcome_for_decision`.** The rule lives in that function, so it covers decision outcome rows only. Episode direct-text releases (`record_direct_text_release`, called from `episode_materials.py` and `episode_recovery.py`) hash the exact text that crossed the boundary and record as today. Canonical subject notices (`canonical_subject_notices`) claim and append their own batched rows and record as today.

### D4. The dedup interaction

`_claim_path_outcome` dedups on (path, outcome, level). Its claim comes after the skip, so a skipped path never claims or records the key. With the skip in `_outcome_for_decision`, which every route calls, no route claims or records the key for an ordinary path. No later route finds a claimed key and re-reads it for a different reason, and none finds an unclaimed key and records a row that an earlier route skipped. A path that is not ordinary claims and records as today, once per key. The key holds no audience. A provider is decided for only under an API placement, where no row skips (D1b), so the dedup claims keys in today's order there.

### Rejected alternatives

- **An `admission_only` flag so that only the admission recorders skip.** It leaves every guard, packet and artifact-gate row in place, and those rows are what a store-mode owner pays for next. It also splits one rule into two.
- **Skip for every principal.** A restricted principal's full-release rows say what a ceiling, RAW or a provider boundary let it read. Dropping them would remove that record. Some decisions already leave no such row (see the debt below), so this reason covers only the rows that this change would newly drop.
- **Skip every outcome, as the whole-vault skip does.** It drops withheld rows, which hides a content-floor refusal.
- **Use `_page_local_path` as the predicate.** It refuses non-Markdown files, so every ordinary binary would keep being read in full.
- **Keep the rows and take the hashes from stored evidence, with no byte read.** It keeps rows that the spec says ungoverned recall must not produce.
- **Give the empty policy a release identity so that verdicts are published across requests.** Deferred. After this rule lands, measure the remaining cost before this is reconsidered. An earlier version of this change set the identity, a kept-projection cache and a held-read change, and routed every admission consumer through the receipt-writing judge, which would have changed outcomes.

### Debt, not fixed here

The class route publishes from stored `simple` facts, derived at commit time. Moving a page into or out of a collection layer does not invalidate those facts, under any policy. This change does not read or rely on that cache, because `_receipt_ordinary_path` reads the path alone. The debt remains for the class route's verdicts.

The whole-vault skip drops withheld rows as well as full releases, in a vault whose store routes no path. The change keeps that test as it is. It does not change which rows that test drops.

Existing debt, low: under an empty policy, `release_level_for` and `_annotate_page` already return before they record for any path outside a collection layer, restricted callers included. Their test is `policy.empty and ownership.owned(...) is None`, which no principal check guards. `_decide_path` returns a full decision on the same test with no row of its own, and the recorders that call it do write rows. So a restricted principal's full-release row is not the only record of what it read: the rows that those two functions skip are already absent. This change does not widen or narrow that. A later change could decide whether those two skips should honour the principal as D1a does.

Existing debt, low: the whole-vault skip calls `_file_policy_empty(vault_root, policy)` with no principal. Under a bound writer it therefore asks about the request's caller, not the decided principal, which differs for a provider. `_file_policy_empty` already takes a `principal`, so the fix is to pass the one D1a adds.

## Risks / Trade-offs

- **Receipt delta.** A reader that counted full-release rows for an unrestricted principal under an empty policy and a collection store sees fewer. This follows the existing requirement. Withheld rows stay, which a vault whose store routes no path does not write.
- **No receipt for an ordinary full release.** `emit_boundary_receipt` appends a disclosure receipt only when the boundary recorded an outcome or the request's caller is restricted. For an unrestricted caller whose request recorded only skipped rows, the boundary now appends none. In a vault whose store routes a path, a receipt-store failure therefore no longer refuses those reads. A vault with no collection store has this property today. A request that also records a row, such as a collection-layer page or any page under an API placement, still appends and still fails closed. A restricted caller's boundary still appends.
- **An API placement saves nothing.** A deployment whose context-fit or method-fit configuration selects the `api` placement keeps every row and every read (D1b). The saving applies to a deployment with a local placement or with no configuration.
- **A path that becomes collection-owned with no byte change.** `ownership.relevant` reads the path alone, so the next request records it again with no cache to retire.
- **Scale and performance.** The change removes a per-candidate append and a per-candidate read for a full release, including the full read of each ordinary binary. `_receipt_ordinary_path` does a few string and state checks for each path. The principal test runs once per principal per collector (D1a), so the authorization-session read happens once for each principal bound to such a session and is not repeated per path. A failed read is memoized as restricted, so it is not repeated per path either. The memo holds one boolean per principal and ends with the boundary. It adds no query per path and no cross-request cache. The placement test reads each configuration file once per boundary (D1b). Under an API placement the request keeps one read and one row per page, as today.

## Proof

The new module `tests/test_empty_policy_admission_receipts.py` runs on a temporary store-mode vault with an enrolled collection store and an empty `_Governance`. It holds these ordinary paths: Markdown pages and binaries. It adds a collection-layer page, a RAW-marked page and a payload-tree page.

The owner requests also run on a variant of that vault with one tombstoned page, which no longer exists. `release_walk_filter` sets `owned = None` when any tombstone exists, so it sends every owner candidate through `keep`, to `_verdict` and Route 3 (`_stored_admission_many` through `judge_many`). The variant adds the tombstone where every reader computes the tombstone set, because an ungoverned delete writes none.

The baseline is the old behaviour. The test patches `_receipt_row_skipped` and `_unrestricted_full_release` to always return False. The test does not patch `_receipt_ordinary_path`, because `_page_local_path` also calls it, and patching it would disable verdict publication and change the verdicts that case 1 compares. The test vault has an enrolled store that routes paths, so the whole-vault skip is false there, and the patched helper gives the old behaviour exactly. Each request runs once with the rule and once with the patch, and the test compares the two. It clears every cache between the two runs.

**The byte counter.** It wraps `_receipt_bytes`, which only `_outcome_for_decision` calls, and records the vault-relative path and the length of each read. It counts the receipt's reads alone, so the assertion is direct: for a cold request the baseline reads each ordinary path that a recorder without a hash recorded, in full, and the new run reads no ordinary path. `content_permits` calls `_held_fast_evidence` for every candidate whether or not a receipt follows, so the test does not assert that it is never called and does not check a calling frame. A held-report request is out of scope: its `_held_fast_evidence` answers from held evidence and `_receipt_bytes` is not reached.

**The evidence counter.** It wraps `page_admission.evidence`, which only Route 3 calls. Neither run looks up an ordinary path, which confirms that no request reaches Route 3.

**Which assertion applies.** A recorder that passes no hash reaches `_receipt_bytes` today, so for it the test asserts that no row is recorded and that the cold byte count drops by the path's size. A recorder that passes a hash reads no bytes in `_outcome_for_decision`, so for it the test asserts only that the row is absent. Both runs also assert that no evidence is looked up.

**The request behind each asserted path.** Each line is one cold owner request in the test vault, with an ordinary Markdown page and an ordinary binary among its candidates: `activate_context`, `ask_memory`, `list_directory`, `connect_memory` `graph-context` and `schema_memory` `census`. For each, the cold baseline must itself record at least one owner full-release row on an ordinary path from a recorder that passes no hash, and `_receipt_bytes` must read that path. A baseline with no such row fails the test, so no sample passes vacuously. For `activate_context`, a page that the answer serves is among the baseline's read paths. Each of these assertions runs on both variants. The test warns with the recorders that each request reaches, and the first CI run pins their names (task 1.4).

Recorders that no request above reaches are covered by the shared helper in D1 (see D2) and have no request-level test in this change: `guard_referents`, `_PacketRelease.decide`, `_ArtifactReferenceGate._permits` and `annotate_dataset`. The test claims nothing about them beyond the helper's direct cases (cases 3 to 6, 10 and 12).

Cases:

1. The admitted set and every served unit's verdict for an unrestricted principal are equal with and without the rule. The answers carry the admitted set. For each recorder, ordinary path and audience that reach `_outcome_for_decision` in both runs, the decisions are equal. The test compares decisions, not whole call lists.
2. A cold request writes no row for an ordinary Markdown path or an ordinary binary on any request above, on both variants, with the byte and evidence assertions that apply to its recorder, and its baseline recorded such a row (no vacuous sample). A warm repeat writes no row either. A served ordinary page is among the paths checked.
3. A collection-layer page, a RAW-marked page and a payload-tree page record their rows as today, in a vault whose store routes a path.
4. A request under a bound writer still records.
5. A decision of `None` still records its withheld row. In production a tombstoned ordinary path produces it: `_decide_path` returns `None` for a tombstoned path before any policy test, and `_PacketRelease.decide` then records the withheld row. The test passes `decision=None` to `_outcome_for_decision` directly, because the rule reads only the decision it receives.
6. A withheld row for an ordinary path still records under an empty policy. This case exercises a restricted principal: a principal with a read view, and a principal whose audience is not the owner's. Only case 12 covers a withheld or `release_authorized` row for the unrestricted principal. An end-to-end withhold exists, so the test needs no unit-level stand-in. The request selects the served read view (`principal.with_read_view("owner_memory")`). An empty policy declares no scope that serves a view, so `connector_boundary.ceiling` raises `ReadViewUndeclared`, `content_permits` is false and `_decide_path` returns `Decision(DISCLOSURE_MIN)`. The recorder then writes a withheld row for each ordinary path. A host connector configuration (`EVERMATTER_CONNECTOR_BOUNDARY_CONFIG`) gives the same result: an empty policy has no scope to deny, so `_read_snapshot` raises `BoundaryUnavailable`. A connector ceiling that denies a scope cannot withhold here: no scope exists. A non-owner principal that receives an ordinary path in full keeps its full-release row. The test checks that with a direct `_outcome_for_decision` call for a principal whose audience is not the owner's, inside a disclosure boundary.
7. Adding the first policy file makes an ordinary full release record its row again. A direct `_outcome_for_decision` call under the non-empty policy proves the policy clause, with no request.
8. A request whose only outcomes were skipped rows appends no receipt for an unrestricted caller, so a failing receipt store does not refuse it.
9. An API placement keeps every row. The test writes a context-fit configuration with the `api` placement outside the vault and names it in `EVERMATTER_CONTEXT_FIT_CONFIG`. It runs the owner's `activate_context` request with and without the rule. A planted `context_fit._complete` records the candidates sent to the provider and fails as an unavailable provider. The test asserts that the request sent its candidates once, that a recorded row exists for each candidate page sent, and that the recorded rows and the receipt reads are identical with and without the rule.
10. A restriction answer that fails keeps the row, and is not asked again. The test calls `_outcome_for_decision` directly, for several ordinary paths with a full release, inside one disclosure boundary. It wraps `caller_restricted` so that it raises `OSError`, and then `request_budget.ReadBudgetExhausted`, only when called with the keyword `principal` set, which is the one call that the memo makes. `emit_boundary_receipt` calls it with no principal, so a global patch is wrong: it would raise `ReceiptUnavailableError` there. In both runs the test asserts that every path records its row, that nothing escapes `_outcome_for_decision`, and that the wrapper ran once, because the failure is memoized as restricted. A decision made with `principal=None` also keeps its row.
11. The restriction answer is asked once per principal. The test runs the direct calls of case 10, with no failure, for many ordinary paths and two principals inside one boundary. It counts the memo misses inside `_unrestricted_full_release`, where the memo lives, as the calls of the wrapped `caller_restricted` that carry `principal`. No other code runs in that test, so each such call is one miss. It asserts one miss per principal and that `restricted_by_principal` holds two entries. A count of every `caller_restricted` call is wrong: `emit_boundary_receipt` and other callers also call it.

12. The outcome and level clauses are tested directly. Inside one disclosure boundary, in the case 3 vault, the test calls `_outcome_for_decision` for an ordinary path and the unrestricted owner principal three times: (a) with `Decision(DISCLOSURE_MIN)` and outcome `"withheld"`, (b) with a full decision and outcome `"release_authorized"`, and (c) with outcome `"released"` and a decision one level below `DISCLOSURE_MAX`. It asserts that each call records a row. An implementation that lacks the outcome clause skips (b), and one that lacks the level clause skips (c); each fails.
13. A placement configuration that cannot be read keeps the row. With `EVERMATTER_CONTEXT_FIT_CONFIG` naming a missing file, a direct `_outcome_for_decision` call for an ordinary full release to the owner records its row.

The high-level check is cases 1, 2 and 9 together: equal verdicts, and no rows, no receipt byte reads and no evidence lookups for the owner on both variants, and every row and read kept under an API placement. No model judgement is involved, so no real-model run applies.

## Rollback

One revert of the edits restores the earlier behaviour. No stored data changes.
