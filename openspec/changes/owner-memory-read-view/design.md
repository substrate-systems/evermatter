# Design

## Context

See proposal.md for the need. Paths are relative to `src/evermatter/` unless they start with `tests/` or `openspec/`. Line numbers are at `da992393af`.

The kernel already has one per-request content floor that runs before ranking: the connector ceiling.

- `find.caller_admission` builds the admitted set before the ranking lanes and the corpus statistics (`find.py:765-786, 1677-1689, 1889-1891`).
- The vector top-k admits row by row inside selection (`embedding_index.py:1137-1167`). The unit lane admits units by parent page (`embedding_index.py:3880-3910`).
- Activation and context views read the same floors (`activation.py:82`, `context_views.py:315`, `context_pack.py:1367`).
- Walks count admitted pages only (`governance/egress.py:9297`, and the N1c note at `:9310-9325`).
- The floors "cannot be widened by owner status or grants" (`governance/egress.py:2266-2269`).

The ceiling is empty for an owner with no connector entry, and an empty ceiling admits every page (`governance/connector_boundary.py:463-468`). `unrestricted` returns true when no connector configuration exists (`:341-346`). The release default is open, and `default_deny` never applies to the owner (`governance/decisions.py:10-15`).

The governance kernel already states the rule that this change extends (`openspec/specs/governance-kernel/spec.md:1292`). A restricted read equals the read of the vault without the pages withheld from the reader. The store visibility parity harness proves it for each registered read (`tests/test_vault_store_visibility_parity.py:306`).

## Goals / Non-Goals

**Goals:**

- A service caller selects an owner-memory view for one call.
- The operations that accept the view rank, count, release and point at admitted pages only.
- The owner's policy decides which pages are owner memory.
- A differential test proves the result for each operation that accepts the view. An operation that accepts it without a sample fails the test.

**Non-Goals:**

- The member view. The member comes only from a gateway-verified subject assertion (`add-service-cell-contract` D7, design.md:225-246). It ships as the read side of that change's Stage 3 (design.md:364), with two subjects added to the test of D10 below.
- The public-knowledge view. Its eligibility must be positive, so a misfiled page never becomes public.
- A view field on REST or on the service profile's typed operations. Stage 1 of `add-service-cell-contract` adds it there.
- A tool schema change, a host setting, an index or a migration. The only new stored state is one optional state compatibility ID (D11).
- The view on any operation that the owner-memory caller does not need now. This change declares it on two only (D1). The full read floor moves to the Stage 3 member-view change, where one missed path leaks: the audit of every owner fast path, shared derived items, walks and listings, pointers on other reads, continuation tokens, and the differential over every registered read.

## Decisions

### D1. Bind the view on the request principal in the MCP wrapper

The MCP wrapper opens the per-call `request_scope` (`command_surface.py:1119-1140`, principal at `:1125`, scope at `:1138`). It reads `io.exomem/read_view` from the request metadata, as `mcp_idempotency_key` reads its key (`command_surface.py:1389-1404`). It binds the view through `RequestPrincipal.with_read_view()`, beside `with_purpose()` (`governance/principal.py:170-174`), in the same scope. The bound principal is a `ViewedPrincipal`, a subclass that carries the view. `RequestPrincipal` gains no field, so a principal without a view keeps the stored form that signed tokens and stored records carry and an earlier release reads. Every leaf under that scope then decides against one principal.

An unknown kind, a reserved kind or a value that is not a non-empty string refuses with `READ_VIEW_UNKNOWN` before the leaf runs.

An operation accepts a view only when it declares the `read_views` feature (D8). The declaration is per door operation, not per grouped command. `inspect_memory` and `manage_memory` each carry many operations, named `<area>.<action>` (`public_surface.py:1-11, 38, 62-69`). The wrapper refuses the key on any other operation with `READ_VIEW_UNSUPPORTED`, before the leaf runs.

This change declares the feature on the operations that the owner-memory caller needs now, and on no other:

- The page search of `search_memory`. Its passage search refuses (D5). Under a view, it also refuses `more` and `deep` with `READ_VIEW_UNSUPPORTED`, because continuation binding and packed context belong to the full floor. The declaration sits on `ask_memory`, the one command behind `search_memory`, and that command refuses `more` and `deep` itself.
- The guarded unit door operations of issue #3970, when they ship: the guarded read, create, supersede and status transition. Each write among them applies both D6 checks. Each operation has its D10 sample.

Every other operation refuses under a view: each other typed read, `recall_context`, the `inspect_memory` operations, and the typed note writes. An MCP prompt or resource read declares no view either. One that sends the key refuses with `READ_VIEW_UNSUPPORTED`, because it would read past the view. `govern_memory`, `maintain_memory` and `capture_source` change policy, maintain the vault or capture Sources, so no view check applies, and they never declare it. An operation joins the view in a later change only when its author declares the feature, applies the checks and adds the sample. The Stage 3 member-view change does that for the reads that the member view needs.

Today only `mcp_idempotency_key` reads request metadata, and it reads only its own key (`command_surface.py:1398-1404`). A release before this change therefore ignores the view key and answers a full owner read. D8 gives the caller the means to detect that.

### D2. A metadata key, not a tool argument

The key leaves every agent tool schema unchanged. Rejected options:

- A `view` argument on each tool. It changes the agent tool schemas, and it must reach every leaf. One forgotten leaf leaks.
- One credential for each view. It removes per-call selection and multiplies rotation.
- Views as caller-named scope lists. A caller could compose its own view. The owner's policy should decide what owner memory is.
- The caller filters a full owner read. The outside pages were already ranked and counted.
- A separate vault for each view. It doubles custody, and memory can no longer relate to knowledge.

This follows two rows of the "Pick by problem" table that `add-service-cell-contract` quotes from the engineering primary-source roster (design.md:101-105). "Untrusted content can influence an outbound action": the policy decides what data flows, not the caller. "The model keeps misusing a tool/MCP surface": the agent tool schemas stay unchanged.

### D3. One governance scope declares the view's membership

A scope gains one optional field, `serves_view`, beside the closed scope fields (`governance/policy.py:135-146`). The policy compile refuses a policy in which two scopes serve one kind. The scope's selectors (paths, projects, tags, types, classes and refs) decide membership, as for any scope (`governance/membership.py:1-9`). A policy edit changes membership on the next read through the fingerprint memo.

C4: the view kinds are protocol tokens that the service contract fixes, like the service feature names (`cell_identity.py:52`). They are not a content category set, so they do not belong in a vocabulary registry. What a vault counts as owner memory is data: the scope's selectors.

### D4. The view joins the connector ceiling through one accessor

Today the ceiling is a set of denied scopes. `permits_scopes(denied, scopes)` admits a scope set that shares no denied scope (`governance/connector_boundary.py:560-562`). Each reader builds that set itself: it calls `snapshot(root, compiled)` and then `denied_scopes(who)`.

The ceiling becomes one value that holds the denied scopes and, under a view, the required view scope. One accessor in `connector_boundary` returns it for a principal. `denied_scopes` becomes private to that accessor, so a new reader cannot build a ceiling without the view.

1. `permits_scopes` also requires the view scope in the page's scope set.
2. `_ceiling_gate` admits on an empty ceiling only when no view is bound (`:463-468`).
3. `unrestricted` and `release_view` return false under a view, also when no connector configuration exists (`:305-308, 341-346`). `egress.unrestricted_content_access` follows (`governance/egress.py:2214-2217`).
4. `cache_identity`, `ceiling_identity` and `admission_identity` include the view (`:301-338`). Every verdict and result cache keyed on them splits by view.

`write_ceiling` reads the accessor without the view, because D6's first check is the caller's write ceiling without the view. D6's second check applies the view scope.

At `da992393af`, these readers build a ceiling and move to the accessor:

- inside `connector_boundary`: the identities (`:321, 338`), `unrestricted` (`:344`), `decide_scopes` (`:365-381`), `permits` (`:420`), `permits_filter` (`:446`), `_scope_sets_filter` (`:492`) and `write_ceiling` (`:615`);
- structured collection rows, through `decide_scopes` (`collection_store/governance.py:1999-2012, 3287`);
- `governance/egress.py:3161-3162` and `:10349-10359`;
- `vocabulary_auxiliaries.py:424-425`.

Three more readers test only whether a connector configuration exists: `state_migration.py:877` and `vault_portability.py:1196, 1261`. They serve maintenance and portability commands, which refuse under a view (D1).

In store mode, `release_basis` takes `filtering` from `restricted_release_filter` and `denied` from `admission_identity` (`governance/egress.py:9604-9668`). `scope_set_level` calls `permits_scopes` (`:9733-9741`). The admitted view fills `LEVEL_FULL` for a caller that does not filter (`governance/admitted_view.py:150-155`), and its kept cuts key on the view's values (`:71-76`). With the ceiling value above, a caller under a view filters, so the store path needs no separate branch. In file mode, `file_mode_restricted_caller` reads `unrestricted` and `unrestricted_content_access` (`governance/egress.py:9815-9831`), so it routes a view caller to the restricted path.

That routing follows from step 3 and needs no separate work. New vaults start in file mode (`docs/deployment.md:1203`), so D10 runs the declared operations in both modes. The audit of every other owner fast path that decides disclosure moves to the Stage 3 member-view change. It covers the references to `unrestricted_content_access` and the comparisons of an audience with `OWNER_AUDIENCE`. Until then, every operation that could reach such a path refuses under a view (D1).

A caller under a view is a filtering caller, the owner included. In store mode it therefore takes the effects that the kernel names for a filtering caller (`openspec/specs/governance-kernel/spec.md:1294`). Two matter to a service caller:

- A page with a pending derivation is absent until the pass derives it (`:1322-1336`). A note that the caller has just written can be absent from its next search.
- A whole-vault maintenance mode receives the owner-only refusal (`:1352`). D1 already refuses maintenance under a view.

### D5. Enforcement on the declared operations

Owner memory alone would need only `find`'s `admit_path`, because the owner may read every page without a view. The view still applies through the ceiling (D4), so later views reuse the seam. This change applies it on the two declared operations:

| Operation | Where the view applies, before ranking or release |
|---|---|
| `search_memory` page search | `caller_admission`, then `admitted_paths`, before the lanes and the corpus statistics (`find.py:765-786, 1677-1689`). The vector `_top_admitted` (`embedding_index.py:1137`), the unit lane (`:3880-3910`) and relation filters with `keep=admit_path` (`find.py:2269`). Hit pointers, such as `superseded_by`, pass the reference gate (`governance/egress.py:9277`), which reads the ceiling. |
| Passage search | Refuses under any view with `PASSAGE_AUTHORITY_REQUIRED`, because it requires whole-namespace authority (`passage_evidence.py:506-517`). |
| Guarded read of #3970 | Terminal release through `egress.content_permits` (`governance/egress.py:2306`). An outside page refuses as a missing page. Its history page passes `compiled_history._admitted_entry` (`compiled_history.py:468`). |
| Guarded writes of #3970 | D6. |

Every other read path keeps its floors and meets no view in this change, because its operation refuses under one (D1).

### D6. A view only narrows writes

A view never admits a write that the same caller could not make without the view. Under a view, a write must pass two checks:

1. The write ceiling that the caller has without the view admits it. For an owner with no connector restriction, `write_ceiling` returns none (`governance/connector_boundary.py:600-625`), so the owner passes. A restricted writer still creates only in a capture folder (`_target_admitted`, `:664-667`).
2. The resulting page belongs to the view scope. The kernel decides it from the proposed page alone.

The first check reads the ceiling without the view at every write admission, a side-effect write included. A vocabulary auxiliary that a status write binds lies outside the view scope's selectors, so its admission (`vocabulary_auxiliaries.primary_admission`) reads the ceiling with `view=False`. The second check, in the semantic preflight, decides the primary page.

A write that passes the first check and fails the second refuses with `READ_VIEW_WRITE_OUTSIDE`. That refusal names no path. A write that fails the first check keeps its existing refusal. A target that exists outside the view receives the answer for a target that does not exist: `NOT_FOUND` for a status transition and `OLD_NOT_FOUND` for a supersede.

Under a view, the name of a note that a create or a supersede makes never depends on an outside page:

- The file name ends with `-` and the last eight hex digits of the draft id (`read_view.name_tag`). The name never takes a number, so an outside page in the same folder cannot change it. A draft id under a view must be a UUID.
- The second check decides the proposed page from its path and bytes. No numbering runs before it.

A draft token is unsigned, so the destination that it names proves nothing. Under a view, a create or supersede commit counts as a resend only when the draft's relation-review receipt proves the commit (`relation_review.receipt_proves_commit`). The receipt must match the draft id, the token hash, the draft hash, which binds the content fingerprint, the destination and the operation.

- The service reads that receipt under `_Schema/relation-reviews/` with the ceiling without the view, as the first check reads. No view scope selects the receipt.
- A proven resend's note must pass both checks from its path and bytes, or the call refuses with `WRITE_REFUSED`. This runs before the dispatcher's key replay (`add-guarded-note-operations` D7). A replay therefore never answers for a created note or a supersede's successor outside the view.
- An unproven token must name a destination that carries its draft's name tag, or the call refuses with `INVALID_DRAFT_TOKEN`. A forged destination therefore answers alike for an outside page and a missing page.
- A preview made without the view carries no tag, so a commit of it under the view refuses with `INVALID_DRAFT_TOKEN`. The caller previews again under the view.

A write therefore reveals an outside page only to a caller that already holds its exact name. That residual is accepted: a caller that knows an outside note's tagged file name or its note id can still learn that the note exists, through `DRAFT_DESTINATION_OCCUPIED` or `DRAFT_ID_IN_USE`.

A reply under a view alone may name a page that no page holds, such as a create preview's own destination. The terminal filter releases that name, because a missing-alike refusal names it too. A denied scope keeps its refusal of such a name.

### D7. Refusal codes

The four codes go through the one status map (`cli_ops.http_status_for`, `cli_ops.py:628-638`) and the coded-refusal path (`public_refusal`, `cli_ops.py:600-613`). Each takes the default status, 400.

- `READ_VIEW_UNKNOWN`: the value is not a served kind.
- `READ_VIEW_UNDECLARED`: no scope serves the kind. The cell never answers an empty result instead, because a caller cannot tell an empty view from an undeclared one.
- `READ_VIEW_WRITE_OUTSIDE`: see D6.
- `READ_VIEW_UNSUPPORTED`: the command does not declare `read_views` (D1).

### D8. The reply echoes the view, and discovery lists the kinds

Each successful reply under a view carries `io.exomem/read_view` in the result `_meta`. Result `_meta` keeps every tool output schema unchanged. The page budget reserves its bytes, as it reserves the SDK's server stamp (`record_page.py:60-72`).

A refusal carries no page, so it carries no echo. The caller reads a refusal by its code.

A reply under a view carries no save notice and no unsettled-writes block. Both report the caller's other writes, which can name pages outside the view.

The service contract builds its features from command declarations (`cell_identity.py:45-59`, key at `capabilities.py:16`). The operations that D1 names declare the feature `read_views`. The contract adds a `read_views` list of the kinds that the release serves.

A caller that needs a view requires the feature when it opens a session. It treats a reply without the matching echo as unconfirmed and does not use it. This guards against a release that ignores the key (D1).

### D9. Moved: the narrow vector read

The narrow vector read leaves this change for a later change. On a `service-v1` cell, a view search scans every chunk row and admits row by row, as a search by any filtering caller does (`embedding_index.py:3563-3576, 3686`).

### D10. The proof is a differential test through the MCP door

The test extends the store visibility parity harness and reuses its delete-and-compare step (`tests/test_vault_store_visibility_parity.py:306-352`). The view arm runs each operation that declares `read_views`, and takes that list from the declarations. An operation that declares the feature without a sample fails the run before any comparison. The run over every registered read moves to the Stage 3 member-view change.

The view arm differs from the existing arms in four ways:

1. It calls a started server through an MCP client session, with the key in the request metadata. `tests/test_membench_tool_selection_canonical.py:467-509` shows the session pattern.
2. Its fixture holds owner-memory notes inside the view and three outside pages: a note outside the view's folder, a note in it under the excluded tag, and a Markdown page of type `source`. Inside notes link to an outside note, and one is superseded by it. Each outside page carries a unique canary in its title, body, tags and slug.
3. Its arguments are hostile. They include outside canaries as queries, outside paths, unit refs, `relation_of` values and tags of outside pages. They also include `more`, `deep` and a passage search, which must refuse.
4. It runs in store mode and in file mode.

Each write operation that declares `read_views` has a write sample in the same run. The sample sends the write under the view with an outside target and with a result outside the scope. It checks the D6 refusals, and that the outside-target refusal equals a missing target's refusal. A declared write without a sample fails the run, as a read does.

The proof is the equality check: each reply on FULL equals the same call's reply on TWIN, the vault without its outside pages. The run asserts no canary absence, because inside notes name an outside note's slug and TWIN keeps that text. It covers no compiled note and no captured Source with passages; the passage search refuses under the view.

Equality with the reduced vault proves that outside pages were never ranked. It fails when outside pages move corpus statistics, graph features, counts or a kept `signals.vector_score` (D12). As for any filtering caller, the only allowed differences are the kernel's named effects and exceptions (`openspec/specs/governance-kernel/spec.md:1294`).

### D11. A declared view records a state floor

An older release does not know `serves_view`. Its policy compile refuses the field with `unknown_field` (`governance/policy.py:222-232`). A cold start then serves the blocked floor (`:973-978, 1252-1263`). The declaration therefore records one optional state compatibility ID, `read-views-v1`, beside the existing ones (`state_migration.py:45-66`).

1. The policy commit (`governance/tool.py:4971`) records the ID through `_record_optional` before it commits a policy with a `serves_view` scope (`state_migration.py:512-531`).
2. The policy commit drops the ID after it commits a policy with no `serves_view` scope left.
3. The ID joins the closed optional catalog and the runtime's supported list (`state_migration.py:62-66, 267-279`).
4. The commit calls `_record_optional` only when the ID's presence must change. A policy commit on a cell that already records the ID, and keeps a scope, does not reach the checks below.

**Authority check.** `_record_optional` requires an `authority_check` and calls it under the migration lock, before and after it reads the manifest (`state_migration.py:366-379, 527-528`). The policy commit passes a check that the running release lists `read-views-v1` among `supported_state_compatibility_ids()` and that the process is not in service standby. `artifact_lifecycle.supports` makes the same check for its own ID, and passes it as `authority_check` (`artifact_lifecycle.py:41-46, 63-69`).

`_record_optional` refuses with `StateMigrationOfflineRequired` while a governance rollback or a governance adoption is pending in the manifest, or while a physical state family is not ready (`state_migration.py:520-526`).

- A commit that would add the first serving scope then refuses before it commits, with that reason. The owner declares the scope again after the rollback or adoption settles.
- A commit that removes the last serving scope commits, and its drop refuses. The ID stays, which keeps the floor only, as after a crash. The next policy commit with no serving scope drops it.

The order follows the vault-store activation (`state_migration.py:436-439`). A crash between the record and the commit leaves the ID without a scope. That keeps the floor only, and the next policy commit drops the ID. The commit runs in a serving process, so it passes a lock timeout, as the held-upload cancellation does (`state_migration.py:497-509`). A vault without complete state refuses the declaration, because `_record_optional` requires complete state (`:366-379`).

An older release reads the ID as unknown. Its service start refuses the vault before any policy compile (`state_migration.py:292-312`, `service_manager.py:1793-1800`). So a withdrawal below this release fails readiness on a declaring cell. cellctl restores the cell from its restore point, and the rollout pauses (`docs/runbooks/cloud-platform-deploy.md:1085-1096`). Only a cell that declares a serving scope gets this floor. A legacy policy file that the owner writes by hand, with a `serves_view` scope, records no floor, because only the policy commit records it. Such a cell withdraws below this release to the blocked floor, as any hand-edited policy that an older release cannot compile does. Every other cell withdraws as before, so the release needs no fleet barrier.

### D12. A view search can rank by cosine

Page search defaults to `mode: "hybrid"`: BM25 and vectors fused by reciprocal rank, a graph lane, and multipliers after fusion (`find.py:1808-1822`, `find_candidates.py:1405-1455`). A hit's `score` is that fused score. A service caller that places scores on its own similarity scale needs one vector lane and the cosine.

`search_memory`'s `options` already pass `mode`, `graph`, `rerank`, `prefer_compiled`, `prefer_active` and `prefer_used` to the `ask_memory` leaf (`public_tools.py:346-348, 369-375`; `commands.py:7372-7380`). `prefer_compiled` and `prefer_active` default to true and apply multipliers after fusion also in vector mode (`find_policy.py:276-290`, `find_candidates.py:1435-1450`). A cosine-ordered search therefore sets both to false, with `prefer_used`, `graph` and `rerank`. Two pieces are missing:

1. `temporal`. A query that reads as temporal gains a recency lane and a recency boost (`find.py:1843-1846`, `find_candidates.py:1371-1379`). `find` takes `temporal` (`find.py:1735`), but `ask_memory` does not. `ask_memory` gains it and passes it to `find`. Its default stays true, so a call without it behaves as before.
2. The cosine. A hit's cosine is `signals.vector_score`, the best chunk's similarity (`find_types.py:593-594`, `find_candidates.py:632-641`). `op_find` strips it, with the other pre-admission signals, for every caller that anything could be withheld from (`commands.py:2781-2790, 3439-3447`). A caller under a view is such a caller (D4). Under a view, in `mode: "vector"`, the reply keeps `vector_score`. The vector lane admits inside selection (`embedding_index.py:1137-1167`), so no outside page holds a candidate position. D10 compares the kept score with TWIN's. Every other pre-admission signal stays stripped.

## Risks / Trade-offs

- An owner fast path or a cache that skips the ceiling serves outside material. → Only the declared operations accept a view (D1), and D10 covers each in both modes. The audit of every owner fast path comes with the Stage 3 member-view change, before any other operation declares the feature.
- With no connector configuration, `unrestricted` returns true today. → D4 makes the view independent of a connector snapshot.
- A memory note filed outside the scope is invisible to the view: a miss, not a leak. → D6 keeps writes under the view inside the scope.
- A release before this change ignores the key and answers a full read. → The caller requires the feature and checks the echo (D8).
- The declared scope makes an empty policy non-empty for every caller. → Migration step 2 and the user note state the effects.
- A release before this change cannot compile a policy that names `serves_view`. → The declaration records a state floor (D11). An older release refuses to start on that cell, and cellctl restores it.
- The view serves two operations only, so a caller that needs recall or browsing under a view must wait for Stage 3. → Accepted: the owner-memory caller needs search and the guarded unit operations only.
- Admission adds one membership test per page. → It is memoized per request and by policy fingerprint.
- A view search on a `service-v1` cell still scans every chunk row, as a search by any filtering caller does. → A later change adds the narrow vector read (D9).

## Migration Plan

1. Release the change. A call without the key behaves as before.
2. The owner declares one scope with `serves_view: owner_memory` through `govern_memory` propose and commit. On a vault with no governance policy, this scope makes the policy non-empty for every caller. The `empty` fast paths stop (`governance/policy.py:356-358`). A caller that does not resolve is refused (`collection_store/governance.py:1981-1982`). A non-owner connector becomes a restricted writer, which creates only in a capture folder (`governance/connector_boundary.py:600-616`).
3. The service caller requires the `read_views` feature, sends the key, and checks the echo.

Rollback of the caller: the caller stops sending the key. No stored data changes.

Rollback of the release: an older release does not know `serves_view`. It refuses the policy compile with `unknown_field` (`governance/policy.py:222-232`). A running process keeps its last good policy. A cold start serves the blocked floor, which refuses every governed read (`governance/policy.py:973-978, 1252-1263`). D11 prevents that: a declaring cell records a state floor, so an older release refuses to start it, and cellctl restores the cell. To withdraw such a cell below this release, the owner first removes the last `serves_view` scope with this release. That commit drops the floor. The runbook lists the floor beside the others (`docs/runbooks/cloud-platform-deploy.md:1085-1096`).

## Open Questions

- Deferred to Stage 2 of `add-service-cell-contract`: whether the tenant's grant must name the view for a service principal (that change's D6, design.md:206-223). Until then any principal may select `owner_memory`, because the view only removes material.
