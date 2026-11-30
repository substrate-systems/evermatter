# Design: let existing links reach recall

## Context

Evermatter keeps Markdown canonical and derives a SQLite graph sidecar from it (`epistemic_graph.py`). Recall reads that graph for anchor neighbourhoods, a graph lane and links on task leads (`working_set.py`). Since `follow-typed-edges-in-recall` (archived 2026-11-20), served leads carry their typed links.

Collection manifests are already graph nodes and catalogue entries, in file mode and in store mode. A bare `[[<collection title>]]` already resolves to its manifest by title. The losses this change addresses come later: a Records link value that a capped walk misses, and recall that drops or never serves the links it holds.

Sources: "Effective context engineering for AI agents" (Anthropic, 2025-09-29), on small loaded context and reaching detail through references; "The components of agent memory" (Anthropic, 2026-11), on linked memory pages, an offline consolidation pass, and gains that grow with the link count.

## Goals / Non-Goals

**Goals**

- A Records link value names its page whenever the page exists and the writer may see it, and never claims a page is missing when it was not checked.
- Recall serves the collection links that it drops today.
- Link health and recall reach are measured, before and after, on the same data.

**Non-Goals**

- No note text changes.
- No alias resolution stage; it moves to stage 3 (see D2).
- No record-row or plan-item graph nodes; they arrive with the programme's walk stage, through the citation reader's per-row visibility.
- No new tool, argument or result field.

## Programme

This change is stage 1 of six. Each later stage gets its own change when its design is settled on the evidence of the stages before it.

| Stage | Outcome |
|---|---|
| 1. Existing links reach recall (this change) | Census and reach measurement; Records links resolve on large vaults; recall serves collection links |
| 2. Linking at write time | Derived links from each write to the entities, collections, rows, plan items and identifiers it names; an existing page or row named before a duplicate row is added |
| 3. Hubs and indexes | One page per recurring entity with a short current state, its aliases and typed links; a unique alias resolves a link on the read side; domain maps list hubs first |
| 4. Recall walks the graph | From a turn's entities to their hubs and one or two hops out; row and plan-item nodes with per-row visibility |
| 5. Consolidation pass | Scheduled and on-demand proposals (link repairs, stale summaries, supersession marks, duplicate folds), applied through the governed curation lane with a change log |
| 6. Measure | The census and reach every stage; an answer-level check on held-out cases before stage 5's first bulk application |

Rules for the whole programme: derive links as graph rows before rewriting any note; apply no bulk rewrite before the owner has seen measured results; keep hubs short maps that point to units, because a summary page can stand in for the sources it restates.

## Decisions

### D1. Records link values resolve without a vault walk where they can

`_LinkProjector` (record_governance) resolves a value in this order:

1. A canonical reference is kept, as today.
2. A path-shaped value resolves by the path itself. The file must exist, the writer must be allowed to read it, and its own `exomem_id` names it. This needs no vault index. When an index is available, the existing duplicate-identity check still runs.
3. A bare title uses the borrowed corpus, as today. When the borrow declines, the title resolves from the persisted activation name table through the batched `resolve_names`. The writer's visibility applies, and exactly one visible page must match. The table also holds aliases and folded spellings for activation, so a candidate counts only when the value matches its path, stem or title under the warm resolver's own key. A write therefore resolves the same whether or not the corpus was borrowable, while the stored table is current: a same-title page written after the table's last build is missing from it until the next build. Only then does the capped cold walk run.
4. When no complete index answers, the value is stored as written, and the warning says the value could not be checked now. The code stays `LINK_UNRESOLVED`. A new code would change the tool surface.
5. A page without an identity keeps the value as written. The warning says that the page has no stable id yet. A stored path would be invisible to the citation index, which indexes canonical references only.

Acceptance tests force the borrow to decline, so they cannot pass on a warm corpus by chance. A parity test checks that the cold path and the warm resolver decide each value the same way.

D1 is a correctness fix for new writes. It rewrites no stored value, so a frozen-snapshot measurement cannot show it. Values that earlier writes stored as written stay so until the consolidation stage (5) proposes link repairs.

### D2. Alias resolution waits for the hubs stage

A unique frontmatter alias does not resolve a link in this change. The graph build resolves links from the search catalogue's `(path, title)` rows, and neither that catalogue nor the graph nodes store aliases. An alias stage therefore needs a schema change to both derived stores, which rebuilds them on upgrade, and invalidation that re-derives the pages whose forward reference a new alias resolves. An alias resolves a link only where some page declares it. The stage pays once hub pages carry aliases and the maintenance family's variant-spelling proposals are accepted, so it ships with stage 3. Two rules carry over to that change: write-time link canonicalisation never rewrites a link that only an alias resolves, and learned aliases never resolve links.

### D3. Recall serves collection links

- **Collection links.** A link whose target is a catalogue entry of kind collection ranks above generic links in a lead's link list, so five generic links cannot push it past the five-link cap. It ties with typed links, so five typed links still can. Recall keys on the target's type, not on the relation. Handing these links to the records lane as a route belongs to that lane's change (`serve-records-in-recall`), which wires it after it merges; this change only keeps the links from being dropped.
- **Entity backlinks, measured and not shipped.** Serving the notes that link an entity the turn resolves was built and measured on the frozen snapshot against its own reach gate. It did not pass, so this change does not ship it. The likely cause is that a backlink helps only where the page that holds the fact links the entity the turn names; a plain-text mention or a Records row gives it nothing to follow. The run could not separate that from a second cause: the lane runs after the other task lanes, so on a busy turn it starts with little of the time budget left. The programme's hubs and walk stages measure it again once those links exist, with both causes in view.

Each part shipped only when its own gate passed on the frozen snapshot, base arm against changed arm, same profile:

- **Collection links:** at least one served lead keeps a collection link in the changed arm that the base arm dropped, on the keyed or control queries.
- **On 40 sampled real queries without keys:** no packet newly reports a `budget` or `lane_failed` gap; the median query keeps at least 90% of the base arm's served leads, and every dropped lead is listed for the owner; recall latency is compared per query, changed against base: the geometric mean of the per-query ratios, with a 95% bootstrap interval, fails the part when the interval lies above 1.2. The arms run one after the other, so load that drifts between the runs stays in the ratios: when the interval contains 1.2, both arms run the control again in the opposite order, the ratios of both pairs of runs are pooled, and the part passes only when the pooled geometric mean is at most 1.2; every call stays inside the recall request budget.

A part that fails its gate is removed before merge and the result is reported. A recall that runs out of its time budget drops leads, which is why the control checks budget gaps and latency.

### D4. The census reads the graph and shows unknown

`relation_census.census` gains a `links` section, read in bounded batches from the graph sidecar. It names the generation it read, and it reports:

- link pairs (distinct source page and target) by state: resolved; ambiguous; forward reference, a link that names no page; unresolved, a link that names a page but has no edge;
- resolved links per page, split into written and derived;
- orphan and isolated rates;
- entity pages (activation's entity anchor kind) with an inbound edge;
- forward references grouped by target, with referrer counts;
- collection manifests with inbound links;
- the number of duplicate-fact candidates.

Page classes come from registry attributes: note-type role, anchor kind and the append-only trees. A count that the census cannot compute is "unknown" with its reason, never zero.

### D5. Reach is measured against keys written by someone else

`benchmarks/recall_parity` gains an in-process reach capture and a key-scored scorer. For each keyed case it makes one `recall_context(turn)` call and one `search_memory(turn)` call against a frozen snapshot. A decisive reference counts as:

- **served** when it is a lead, a position, a stance item or a served row;
- **linked** when it is a link on a served lead, or, for a row, its collection manifest is;
- **found** when it is in search's top ten.

The scorer reports paired per-case differences with a bootstrap interval. An independent evaluator writes the keys from the vault's source pages. The building session never writes them. Private cases and snapshots stay outside the repository. The run waits until the snapshot's indexes are ready, and marks itself invalid if they never are.

## Load target and budgets

The load target is 20,000 pages, about 100,000 units and 120,000 edges, with a hub of 10,000 links. Each change below must stay within its budget:

- **D1:** one file read for a path value; one indexed name lookup for a title. A write is never slower than today's capped walk.
- **D3:** a lead's link list keeps its cap of five, so ranking a collection link higher adds no read. The geometric mean of the per-query recall latency ratios may rise by at most 20% (D3 gate).
- **D4:** an offline report with no request budget. It streams graph rows one page at a time, and the optional duplicate-fact scan probes the store in bounded batches of keys.

## Risks / Trade-offs

- **The census becomes a target.** The counts describe connectivity, not quality. Reach and the later answer-level check remain the decision instruments.

## Migration / Rollback

No stored data is rewritten. To roll back, revert the change.
