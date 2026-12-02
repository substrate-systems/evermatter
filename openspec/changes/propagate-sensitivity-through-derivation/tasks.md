# Tasks

## 0. Before building inheritance

- [x] 0.1 On a read-only copy of the owner's graph, measure how far each candidate class spreads under transitive inheritance: dependents per classified page, and classes per entity page. Record the outcome in the design and retain the measurements as private evidence. Reopen D1's transitive rule if the spread makes classes meaningless.
- [x] 0.2 Agree the class-policy read exception with the store owner and reconcile the active canonical store read contract.

## 1. Registry and fields

- [x] 1.1 Add the closed relation behaviour `inherits_sensitivity` and assign it in the core pack to `derived_from`, `evidenced_by`, `cites`, `refines`, `duplicates` and `supersedes`.
- [x] 1.2 Hold `inherited_sensitivity` as a protocol-owned key in `page_fields.py`. Declare `sensitivity_mask` in the `page-fields` pack as a list pointer field with writer `classify`.
- [x] 1.3 Extend classify to clear a floor and to set or clear a mask, each with a reason and a revert, owner principal only. A mask names only a class the page holds now.
- [x] 1.4 Guard removals of own classes at the page and row write boundary when a class policy is active.

## 2. Carry-over at authored writes

- [x] 2.1 Add carry-over to every authored write: one plan, applied to the planned bytes in the store batch path before the access gates, so validation and commit judge the same bytes. Bind only authorized resolutions. Resolve claims that have no target again on each authored write.
- [x] 2.2 Accept `sources` on `add_record` and `edit_record`, within each tool's schema byte ceiling.
- [x] 2.3 Add the one-line `sources` prompt to read results that release a page with effective classes.
- [x] 2.4 Teach agents, in the scaffold references and the capture skill, to name in `sources` or `links` every page whose content a write uses.
- [x] 2.5 Extract the shared claims function from the legacy initializer. A recap written before 3.2 has no `recap_of` field, whether it kept `about` on its page or only in the recorder's ledger, so the legacy initializer leaves its classes unproven and a restricted reader is refused it.
- [x] 2.6 Keep the preceding version's `sources` on an `edit_record` that omits them, and clear them on `sources: []`.

## 3. Live inheritance

- [x] 3.1 Add `page_sensitivity` at the next free owner version. Stage affected sets from canonical bindings and publish their deltas with the intent.
- [x] 3.2 Give episode `about` a graph edge with the behaviour if it has none. The recorder writes the `about` refs its writer can read, and every ref the episode's earlier revisions named, into the recap's `recap_of` field as opaque memory refs, and the `recaps` relation maps that field with `inherits_sensitivity`. While the reference index warms, it keeps every ref the caller gave, because the store binds only the refs its writer can read.
- [x] 3.3 Index `item_sources` by source ref for current row versions; join row classes at decision time.
- [x] 3.4 Key each entry of `admission_memo`, membership `_MEMO`, `_SNAPSHOT_MEMO`, `_PATH_MEMO` and the collection view decisions on its page's and scope parents' generations. Under a class policy, leave the store-mode membership map unused and key admission verdicts on the class proofs.
- [x] 3.5 Check current class scopes and exact representation availability before projected ranking or reduction.
- [x] 3.6 Refuse a class on a page outside the graph with `SENSITIVITY_PAGE_UNTRACKED`; list already-classified pages outside the graph in the release check.
- [x] 3.7 Report unresolved legacy derivation claims and withhold them from class-policy reads until owner verification.
- [x] 3.8 Make `write.commit` plan, carry over and stage any change that no planner planned, so every writer (importer, held-item resolution, repairs) gets the producer; the importer defers on the retryable pending code. Prove that alias repair, initialization and binary moves either change no class input or prepare.
- [x] 3.9 Bind each input's identity, path, revision and class generation, the lineage head, the policy revision and the claim-rule digest. Recheck them inside every commit and raise the store conflict that the batch maps.
- [x] 3.10 Give the preparation slot a tenure and a lease that runs from the seal or last touch, never during a walk, and a named in-boundary staging budget of about 30 ms. The requester discards on refusal, the runner discards abandoned slots and advances walking slots between requests.
- [x] 3.11 Build carry-forward as a compare-and-set of path and revision in the transaction that runs the pending check. Count pages it leaves unresolved in status, and give maintenance a per-page re-derive.
- [x] 3.12 Record tombstones on delete and on a move out of the graph. Bindings inherit them; drop a tombstone once no binding names it; recovery is a root.
- [x] 3.13 Add the claim-rule digest. A change is owner-only under a class policy; mismatched proofs read as unresolved and derive again in slices.
- [x] 3.14 Make an authored claim without a target contribute nothing. Only legacy claims stay unresolved. Update the flow and its test.
- [x] 3.15 Stage a re-key without a pending member, and a quiet root without a walk; the in-commit recheck proves it quiet.

## 4. Disclosure

- [x] 4.1 Make membership subjects carry effective classes, `UNRESOLVED` when not current. List every fact released without a path (counts, rollups, aggregates, snippets, titles, link names, suggestions) and decide each for its pages. Decide binaries by their Evidence page.
- [x] 4.2 Implement indexed pending reads and atomic publication. Prove input generations and durable dependency coverage through supersession and restart.
- [x] 4.3 Add the `sensitivity` selector: no other selector in the same scope, refused in `exclude`, never removing the residual scope, refused on a vault without the store.
- [x] 4.4 Casefold path selectors and exclusions.
- [x] 4.5 Test every registered read operation, MCP resource and prompt with the synthetic canaries. Include a fenced owner before derivation.
- [x] 4.6 Hold class-selecting policies with `SENSITIVITY_STORE_PENDING` on a store vault until restricted reads join page visibility (D7).

## 5. Proof and delivery

- [x] 5.1 Compare the real hold and restricted first read at the load target. Include unaffected reads, saturated preparation and a stalled intent. Cover a hub walk holding the slot with the retry rate of sourced writes during it, an abandoned slot, a rename across 300 citers, and in-boundary staging time against the hold bar.
- [ ] 5.2 Extend the twin-world rig with the direct, cited, episode, uncited copy and unresolved-link cases. Run the blind Opus re-attack before merge.
- [ ] 5.3 Run the full suite, the strict OpenSpec gate and the privacy gate. Obtain two independent reviews, merge, and verify the ordinary release.
