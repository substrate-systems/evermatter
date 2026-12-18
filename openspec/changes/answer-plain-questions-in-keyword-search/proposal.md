## Why

Keyword search requires every word of the query on the page. A question asked in ordinary words therefore finds nothing, even when one page answers it. A second fault hides current knowledge: when an old page matches and its replacement does not, a short result holds only the old page. A third fault defeats exact lookup: the search looks for the quotation marks of a quoted phrase as text, so the phrase matches no page that holds it.

Recall has a related fault. A recall that the deadline cut before it found a lead opens with "Nothing in the part of memory that was searched matches this message." Agents repeat that sentence, so a search that did not finish reads as absence.

## What Changes

- When no page that the caller may see holds a query literally, keyword search ranks pages by BM25 on the query's content words.
- The keyword fallback of hybrid search stays literal, because BM25 has already ranked the query there.
- A quoted phrase matches the pages that hold its words together, without the quotation marks.
- A quoted phrase, a wikilink and a single word stay exact lookups. They return only pages that hold them.
- A query with a literal match keeps its matches, its order and its cost.
- The current successor of a superseded match comes directly before it, ahead of the limit cut. An exact lookup adds it only when it holds the query. A search that asks for history keeps the old page alone.
- A hit that does not hold the query carries `match`: `partial`, or `successor` with the page that matched.
- The corroboration gate of hybrid search does not apply to this BM25 answer.
- A recall that did not finish and found no lead says that it cannot tell, and its summary and next step both point at `search_memory`.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `find-recall-efficiency`: the literal match keeps its exact contract; what keyword search answers beyond it is new.
- `multilingual-recall`: the word-majority gate is stated for hybrid search only.
- `context-activation`: what a recall that did not finish says when it found no lead. This change also amends the two open requirements that said otherwise: "The recall reply leads with its outcome" in `speak-plainly-to-agents`, and "A cut recall names its follow-up call" in `keep-found-context-under-budget`.

## Impact

`find.py`, `find_candidates.py`, `find_policy.py`, `find_results.py`, `find_types.py`, `lexstore.py`, `read_next_action.py`, `recall_summary.py`, `retrieval_explain.py`, `retrieval_models.py` and, under `governance/`, `egress.py`, `projected_retrieval.py` and `projection_runtime.py`. A search hit gains one optional field. The search tool's help and the skill's recall reference change their description of keyword mode. No stored data, schema version or tool parameter changes.
