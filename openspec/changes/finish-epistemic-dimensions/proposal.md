## Why

The change `make-epistemic-language-dynamic` shipped the epistemic language: relation behaviours, kinds and verdicts as registry data, belief units, the governed keys, dimensions with retrieval filters and display behaviours, and labels in any language. Four pieces of it never shipped, and a fifth had no proof run. They were held back for their own reasons:

- Review queues by dimension (`list_review_items` filters and dimension annotations) are withheld until a real-model run shows that the item field helps an agent.
- Current-turn subject precedence in the automatic working set is withheld until its own real-model gate passes, because it changes which subjects recall resolves.
- Grouping and marks in the automatic working set (`recall_context`) and the retrieve-nudge hook stay withheld. The owner chose this on 2026-11-25 when the display check could not run.
- The index-answered dimension filter still needs a typed-edge join on the single-store edge table, a production-sized latency proof, an independent review of the stored-family work, and cold whole-scope admission that parses no unreturned page.
- No run record proves the slices on real models. Pull request #2784 ran only two workflows: invalid-row repair and labelled-unit edits.

This change carries that open work, so the shipped language could be archived into the canonical specs without describing behaviour that does not exist.

## What Changes

- **Review queues by dimension** (`attention-queue` delta, moved unchanged): each review item states the dimensions of its unit, and `list_review_items` accepts dimension-only `filters`. Ships only after real-model evidence.
- **Current-turn subject precedence** (`context-activation` delta, moved unchanged): an exact subject named in the current turn is kept against unrelated weak alternatives. Ships only after its real-model gate.
- **Working-set grouping and marks**: stay withheld, and are recorded here so that the choice stays visible.
- **Index-answered dimensions on the managed runtime**: the open delivery items of the old task 5.5. This applies to the store-mode runtime. The file-mode exception in `structured-retrieval-filters` (an edge dimension is checked on the hits, so a search can return fewer hits than its limit) stays. A change to that contract needs its own delta.
- **Real-model proof** for the shipped slices that have no run record.

The candidate commit for the withheld review and precedence work is `7581eb548` on pull request #2763.

## Impact

- Specs: `attention-queue`, `context-activation`.
- Code: review producers and `list_review_items`, the working-set resolver, the stored-family dimension reader.
- No owner holds this change yet. Each task needs a real-model run or a production-sized measurement before it ships.

- Spec to change: `epistemic-relation-registry` "Epistemic dimensions are registry data" says that unit search results and context packs group by any dimension. Task 1.3 extends that grouping to the working set, which needs a MODIFIED delta of that requirement.
- Design: this change keeps no design of its own. The archived design of `make-epistemic-language-dynamic` holds the decisions its tasks rest on, in the sections "Review queues by dimension", "Stored family eligibility before ranking", "Indexed target proofs for stored family eligibility" and "Current-turn subject precedence".
