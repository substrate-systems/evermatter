## Why

Keyword search requires every word of the query on the page. A question asked in ordinary words therefore finds nothing, even when one page answers it. A second fault hides current knowledge: when an old page matches and its replacement does not, a short result holds only the old page.

## What Changes

- When no page that the caller may see holds a query literally, keyword search ranks pages by BM25 on the query's content words.
- The keyword fallback of hybrid search stays literal, because BM25 has already ranked the query there.
- A quoted phrase, a wikilink and a single word stay exact lookups. They return nothing when nothing matches.
- A query with a literal match keeps its matches, its order and its cost.
- The current successor of a superseded match comes directly before it, ahead of the limit cut. A search that asks for history keeps the old page alone.
- The corroboration gate of hybrid search does not apply to this BM25 answer.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `find-recall-efficiency`: the literal match keeps its exact contract; what keyword search answers beyond it is new.
- `multilingual-recall`: the word-majority gate is stated for hybrid search only.

## Impact

`find.py`, `find_candidates.py`, `find_policy.py`, `lexstore.py`, `retrieval_explain.py` and `governance/projection_runtime.py`. The search tool's help and the skill's recall reference change their description of keyword mode. No stored data, schema version or tool parameter changes.
