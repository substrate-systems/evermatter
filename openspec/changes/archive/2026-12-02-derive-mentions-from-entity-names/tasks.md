# Tasks

Each task names its check. Run the scoped suites while building and the full corpus before delivery (task 4.1).

## 1. The edge

- [x] 1.0 Add the shared exact-name matcher and its Markdown prose boundaries. `test_name_mentions.py` and `test_markdown_regions.py` cover title and alias, longest match, ambiguous names, one-word case, Unicode and excluded text.
- [x] 1.1 Add `name_mention` to the closed origin set in `relation_registry` and to the `mentions` entry of the core relations pack. `test_relation_registry.py` checks the registered origin, the authored-origin boundary and extension validation.
- [x] 1.2 Give `page_graph_rows` the Entity name index from active Entity pages once per pass or commit. In store mode use the resident corpus at the exact revision. `test_vault_store_read_write.py` compares the warmed store graph against a file-mode rebuild of the same bytes after a create, a title change, an alias change and a retirement.
- [x] 1.3 Derive the `name_mention` edges and their `graph_dependencies` rows (design D1). `test_page_row_derivation.py` checks page and unit sources, own Entity, linked and ambiguous names, masked prose, and one edge per Entity. Task 1.2 connects this builder to both graph writers.
- [x] 1.4 Re-derive affected mentions on name changes using dependencies and lexical candidates (design D3). Keep the per-batch bound of 20 and carry remaining work in durable name walks that no reader waits on. Check the workflow in "Proof" and verify that a superseding edit, an edit that keeps the names and a restart preserve pending pages, that the owner pass keeps its cursor, that a walk stopped at a failing page retries alone, also after a store start, and holds back no other walk once a step succeeds or a restart sends it back, that a failed step of several walks charges only a walk whose own step then fails, and that a long walk leaves the other walks in its step their share.
- [x] 1.5 Label the origin in edge, inbound-link and graph-context reads. Count `name_mention` on its own in the census and the audit (design D4). Check that inbound reads label linked and mentioning notes and that the census and audit show separate counts.
- [x] 1.6 Keep derived origins out of find ranking, find's graph hits and referent corroboration, and carry the origin on recall connections (design D1, D4). `test_find_typed_graph_lane.py` checks that an Entity reached only by a mention gets no find hit and no corroboration; `test_typed_connections.py` checks the origin on served connections and that an Entity named in many pages costs its connections read a bounded share of its mentions; `test_task_context_links.py` checks that a lead past the bound says its omitted count is a floor; `test_governance_egress.py` checks that withheld pages leave a restricted reader's mentions and connections unchanged; `test_vault_store_derivation_queue.py` checks that in store mode a connections read that the budget stops marks the seed truncated for the owner and for no restricted caller.
- [x] 1.7 Report an Entity's mention list as pending while a walk for its names runs (design D3). `test_vault_store_derivation_queue.py` checks, in store mode, `pending` until the walk ends, then `available`, and `incomplete` for a walk stopped at a failing page, also after a restart, until a step gets past that page, and never for a walk that only shared a step with it; `test_governance_egress.py` checks that a withheld Entity's walk, and a withheld Entity that restarts a visible Entity's walk, tell a restricted reader nothing.
- [x] 1.8 Derive no mention from the text that a model extracted into an image, audio or video companion page, and none from a table header row (design D7). `test_page_row_derivation.py` checks that the extracted text derives no edge while the caption, the owner's notes and an authored note do, that a legacy page with no ownership boundary derives none, that a document page still derives, and that a table header cell derives none while a sentence beside it does. The extraction test also checks that a name walk offers no key for it.
- [x] 1.9 Let an Entity page's `name_mentions: skip` keep its names out of derivation (design D7). `test_graph_deferred_queue.py` and `test_vault_store_derivation_queue.py` check that setting `skip` removes the Entity's derived edges and setting it back restores them, in file mode and in store mode.
- [x] 1.10 Name the per-Entity switch where agents read Entity guidance: the scaffold's page-types Entity section gives `name_mentions: skip`, its `edit_note` call and how to undo it. Check: the section reads as stated; without it an agent asked to stop one Entity's mentions cannot find the field.

## 2. Proof

- [x] 2.1 Verify the public in-process MCP workflow in `test_retrieval_surface_safety.py`, file and store equality in `test_vault_store_read_write.py`, and both restricted edge ends and a withheld homonym of a linked Entity in `test_governance_egress.py`.
- [x] 2.2 Measure the control (main) and this change on the same instrument, on generated data at the store load target of `make-vault-store-canonical`: 20,000 pages, about 100,000 units and 120,000 edges, one hub with 10,000 links. Measure each of these against its budget:
  - a whole-vault rebuild, reported against the control;
  - a store-mode create and edit, each within the one-second store-thread stretch that the canonical store design sets;
  - a restricted first read after a commit, within about one second;
  - a graph-context read from the hub, within the latency gate's 1,000 ms graph ceiling;
  - `neighbors_for` on the hub seed, with and without the derived edges;
  - `neighbors_for` on the hub seed for a restricted reader whose view withholds most of the hub's mentions, with `derived_per_seed` as a recall connections read sets it, in file mode and in store mode;
  - the drain-batch hold time when a new Entity's name matches about 500 pages;
  - the growth of the `name_mention_fts` table in rows and bytes, and the added edges.

  Run each latency at least five times under the same host conditions, and state the count. Run the control twice on the same instrument. A latency that the control also measures passes when the change's median is within the tolerance of the control's median. The tolerance is the larger of 10% and the control's own run-to-run spread, the difference between its two medians as a share of the smaller; state the tolerance used. The paths with no control counterpart take absolute budgets: the drain-batch hold and a walk step stay within the store's one-second batch stretch, and `neighbors_for` on the hub seed, with `derived_per_seed` as a recall connections read sets it, stays within the 1,000 ms graph ceiling for the owner and for that restricted reader, in each mode. A budget that main already breaks is reported as old debt and does not fail the change. Before the run, rebuild any state that an earlier head of this branch built (no released install has the walk table): that head's walk table has a `path NOT NULL` column or lacks the failed-place columns, and the schema version did not change with either.

  Result, 2026-12-02: the control ran once before and once after the change, and each tolerance is the spread of those two runs. The read paths pass. Deviation: the whole-vault rebuild is reported against the control as this change's cost and is not held to the tolerance. The results are private evidence.

## 3. Precision

- [x] 3.1 Before release, on a copy of a real vault, derive the edges and sample them in three strata by name word count: one word, two words, three or more. Draw 20 edges per stratum at random, or every edge of a stratum that has fewer. A blind judge (the strongest model the subscription covers, not the model that built the change) decides whether each mention means the Entity. Report each stratum's precision with its Wilson 95% interval. Weight each stratum by its share `w` of all derived edges. Report the weighted precision `p = Σ w·p_h` with a stratified Wilson 95% interval: the Wilson interval at the effective sample size `p(1-p) / Σ w²·p_h(1-p_h)/n_h`, or at the whole sample size when that sum is zero. Ship when the weighted lower bound is at least 0.8; otherwise return to design with the failing cases.

  Design D7 records the failure modes this gate exposes and the exclusions that answer them. At most one redesign follows a missed bound. These amendments are recorded before any round-2 data exists:

  - Allocation: draw 60 edges, allocated to the strata in proportion to their shares of all round-2 edges, `N_h/N`, with at least 5 per stratum and largest-remainder rounding. Use seeds 3201 and 3202, and never reuse an earlier sample. The bar stays the weighted stratified Wilson 95% lower bound of at least 0.8.
  - Removed-edge check, informational and outside the bar: also derive with the extraction rule and the table-header rule off. Sample 10 edges that the extraction rule removes and 10 that the table-header rule removes. Mix them blind into the judge file under distinct ids, and report their judged precision separately, so that a reader sees what the exclusions cost. Decision rule: when 6 or more of a rule's 10 removed edges are judged correct, that rule returns to design before release.
  - Stop rule: if round 2 fails, fit no further exclusion. The change returns to proposal with the failing cases of both rounds.
  - Scope: the gate decides for the one real vault that it samples.

  Result, 2026-11-30: the gate passed. The results are private evidence.

## 4. Delivery

- [x] 4.1 Run the scoped suites, the full corpus, ruff, the OpenSpec strict gate and the privacy gate; obtain one independent review with C4, C6 and scale verdicts, and the single-store owner's review of the store-mode part; merge and release.

  [Full CI](https://github.com/substrate-systems/evermatter/actions/runs/46922606319) passed for the merged source. The change shipped in [v0.219.0](https://github.com/substrate-systems/evermatter/releases/tag/v0.219.0).

- [x] 4.2 Synchronize the delta and archive this change with `openspec archive` when every task above has evidence.
