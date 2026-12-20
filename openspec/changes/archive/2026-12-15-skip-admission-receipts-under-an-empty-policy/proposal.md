## Why

An owner whose vault has no policy re-reads and re-hashes every candidate page on every activation. The only purpose of that work is to write a "released" receipt row for each page. The `disclosure-evidence` capability already says that ungoverned recall produces no receipt, so those rows contradict the spec.

The receipt recorder already skips a live decision when the whole vault is provably policy-empty. That test is false as soon as a collection store routes any path. A vault with an enrolled collection store then reads and hashes every ordinary page, and every ordinary binary in full, although no rule can withhold any of them.

## What Changes

1. The existing whole-vault skip in `_outcome_for_decision` gains a per-path skip for a full release. When the policy is empty, the outcome is `released` at the full disclosure level, the path is receipt-ordinary, no API placement is configured and the principal being decided for is unrestricted, the function writes no row and reads no bytes for it. "Unrestricted" is the answer of `caller_restricted(vault_root, principal=who)` in `governance/egress.py`, where `who` is the principal that the recorder decides for: nothing, RAW included, can be withheld from it. That principal is not always the request's caller. An owner's request that fits context for a provider decides for the provider's audience, which is restricted. A restricted principal, such as one under a connector ceiling or a provider, keeps every row, and so does a decision with no bound principal. The skip holds on every request, warm or cold.
2. Under an API placement, every row records as today. When the context-fit or method-fit configuration selects the `api` placement, the deployment sends candidate pages to an external model. The provider's own decision of an ordinary candidate records no row under an empty policy, so the owner's row may be the only record of a page sent. A configuration that cannot be read counts as an API placement.
3. A receipt-ordinary path is one that no per-path rule treats specially: not RAW-marked, not in a payload tree, not in a collection layer, and not read under a bound writer. It may be any file type.
4. A withheld row still records, and so does a decision that is `None` (an unavailable read). A refusal and an unknown stay visible.
5. A path that is not receipt-ordinary records exactly as today: a collection-layer path, a RAW-marked path, a payload-tree path and a path under a bound writer.
6. The rule covers only the decision outcome rows that `_outcome_for_decision` writes. Two other recorders write rows without it and stay as they are: episode direct-text releases (`record_direct_text_release`, called from `episode_materials.py` and `episode_recovery.py`) and canonical subject notices (`canonical_subject_notices`).

The decision is per path. It does not read a cache, so a receipt never depends on cache warmth.

The effect: in a vault whose collection store routes at least one path, under an empty policy, an ordinary path that an unrestricted principal receives in full records no admission or guard row. Today's whole-vault skip applies only to a vault whose store routes no path, and it drops withheld rows too. It has exceptions: it keeps the row of a RAW-marked path, and under a bound writer it keeps the rows of a restricted caller. This change leaves that skip as it is. No release level, no verdict and no admitted set changes.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `disclosure-evidence`: adds the requirement that a receipt-ordinary path writes no receipt row under an empty policy. This capability owns the rule that ungoverned recall produces no receipt.

## Impact

- Code, all in `src/evermatter/governance/egress.py`: `_outcome_for_decision` gains a `principal` parameter that its 21 call sites pass, `DisclosureCollector` gains two memo fields, and three helpers (a path predicate, a placement test and the skip test) are new. The placement test reads each configuration through `context_fit.configured`, once per boundary. `_page_local_path` calls the new predicate for its four shared tests and changes no behaviour.
- Tests: one new module, `tests/test_empty_policy_admission_receipts.py`.
- Stored data: none. No schema, derived table or receipt format changes.
- Behaviour: no page changes its release level. An unrestricted principal under an empty policy has fewer receipt rows, except under an API placement. Every row under an API placement, the rows of a restricted principal, withheld rows, and collection-layer, RAW-marked, payload-tree and bound-writer rows are unchanged.
- API placement: a deployment whose context-fit or method-fit configuration (`EVERMATTER_CONTEXT_FIT_CONFIG`, `EVERMATTER_METHOD_FIT_CONFIG`) selects the `api` placement keeps every row and every read, so it saves nothing. The saving applies to a deployment with a local placement or with no configuration.
- Receipt-store failure: `emit_boundary_receipt` appends a receipt only when the request recorded an outcome or the request's caller is restricted. It reads the collector and the request's caller, never a decided principal. A request whose only outcomes were skipped rows now appends none. A request that also recorded a row, such as any row under an API placement, still appends. In a vault whose store routes a path, a receipt-store failure therefore no longer refuses those ordinary full-release reads. A vault with no collection store has this property today.
- Rollback: one revert restores the earlier behaviour and leaves no stored state behind.
