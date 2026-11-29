# Tasks

Each task names its check. Run the scoped suites while building and the full corpus before delivery (task 4.1).

## 1. The edge

- [x] 1.0 Add the shared exact-name matcher and its Markdown prose boundaries. `test_name_mentions.py` and `test_markdown_regions.py` cover title and alias, longest match, ambiguous names, one-word case, Unicode and excluded text.
- [x] 1.1 Add `name_mention` to the closed origin set in `relation_registry` and to the `mentions` entry of the core relations pack. `test_relation_registry.py` checks the registered origin, the authored-origin boundary and extension validation.
- [x] 1.2 Give `page_graph_rows` the Entity name index from active Entity pages once per pass or commit. In store mode use the resident corpus at the exact revision. `test_vault_store_read_write.py` compares the warmed store graph against a fresh file graph after a create, rename, alias change and retirement.
- [x] 1.3 Derive the `name_mention` edges and their `graph_dependencies` rows (design D1). `test_page_row_derivation.py` checks page and unit sources, own Entity, linked and ambiguous names, masked prose, and one edge per Entity. Task 1.2 connects this builder to both graph writers.
- [x] 1.4 Re-derive affected mentions on name changes using dependencies and lexical candidates (design D3). Keep the per-batch bound of 20 and carry remaining work in durable name walks that no reader waits on. Check the workflow in "Proof" and verify that a superseding edit, an edit that keeps the names and a restart preserve pending pages, that the owner pass keeps its cursor, and that a failing walk holds back no other walk.
- [x] 1.5 Label the origin in edge, inbound-link and graph-context reads. Count `name_mention` on its own in the census and the audit (design D4). Check that inbound reads label linked and mentioning notes and that the census and audit show separate counts.

## 2. Proof

- [x] 2.1 Verify the public in-process MCP workflow in `test_retrieval_surface_safety.py`, file and store equality in `test_vault_store_read_write.py`, and both restricted edge ends and a withheld homonym of a linked Entity in `test_governance_egress.py`.
- [ ] 2.2 Measure, before and after, a whole-vault rebuild, a store-mode create and edit, a graph-context read from a hub, and the drain-batch hold time when a new Entity's name matches about 500 pages, on generated data at the load target (20,000 pages, about 120,000 edges, one hub with 10,000 links). Report the added edges and each latency against its budget.

## 3. Precision

- [ ] 3.1 Before release, on a copy of a real vault, derive the edges and sample 60, stratified by name word count. A blind judge (the strongest model the subscription covers, not the model that built the change) decides whether each mention means the Entity. Report precision with its Wilson 95% interval, per stratum and overall. Ship when the overall lower bound is at least 0.8; otherwise return to design with the failing cases.

## 4. Delivery

- [ ] 4.1 Run the scoped suites, the full corpus, ruff, the OpenSpec strict gate and the privacy gate; obtain one independent review with C4, C6 and scale verdicts, and the single-store owner's review of the store-mode part; merge and release.
- [ ] 4.2 Synchronize the delta and archive this change with `openspec archive` when every task above has evidence.
