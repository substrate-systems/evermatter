# Tasks

## 1. Excerpts

- [x] 1.1 Choose a search hit's excerpt as the window that holds the greatest weight of distinct query words, inside the matched chunk for a semantic hit; keep the old excerpt when no query word occurs; give predicate callers a check that builds no excerpt.
- [x] 1.2 Give a task lead an `excerpt` from its released body, charged in the allowance, dropped before the lead, withheld when the release changed the body; keep it in the compact recall reply.
- [x] 1.3 Add tests: an excerpt from the wrong section, a chunk excerpt that misses its matching line, a lead without its answering line, an excerpt that costs a lead, and a lead excerpt under a release that changed the text.
- [x] 1.4 Measure search and recall latency before and after on the same generated vault.
- [ ] 1.5 Rerun the answer-level evaluation case by case against base and report the shown-but-not-opened class and answer accuracy with intervals (run by the orchestrator).

## 2. Delivery

- [ ] 2.1 Review the exact change independently, with the release plane and the latency budgets as the main risks; resolve findings.
- [ ] 2.2 Merge, then synchronize this delta into the canonical specs and archive this change with `openspec archive`.
