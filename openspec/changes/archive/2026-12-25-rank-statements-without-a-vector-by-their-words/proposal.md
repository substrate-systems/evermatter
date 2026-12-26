# Rank statements without a vector by their words

## Why

A statement gets its vector a moment after its page is saved. A search in one category knows every statement of that category, so it also knows which ones have no vector yet. Until now one such statement turned the search by meaning off for the whole category. When the search simply went on without it, the statements with both ranks pushed it out of the results, even when it held the answer.

## What Changes

- In a search with an exact filter, a statement without a vector takes the rank of its words for the vector lane.
- An unchanged statement of an edited page keeps its vector. Only edited and added statements wait for theirs.
- The result carries the marker `statements_without_vector`, and `search_memory` says it in one sentence.
- An explained search names the borrowed rank and shows no vector rank for that statement.
- The notice on the dimension filter now comes only with the marker of the dimension scan.

## Impact

- Specs: `semantic-unit-retrieval` (three new requirements, one modified), `structured-retrieval-filters` (one modified), `live-index-freshness` (one split in two), `retrieval-explainability` (one new).
- Code: `find.py`, `embedding_index.py`, `retrieval_explain.py`, `commands.py`.

## Limits

- A search without an exact filter. It cannot name the statements that have no vector, so it still refuses vectors from an older image of a page.
- The canonical store. It withholds all rows of a page whose vectors are not proven current, so each statement of that page counts as without a vector there. When a category has all its statements on that page, its vector lane still fails.
- A new statement that shares no word with the query is left out, also when the result has free places.
- A longer new statement that shares only a word that most statements hold can still leave the results until its vector exists. A search by words alone gives it the same place.
- When many new statements share a common word with the query, a hybrid search can return them all before the answer.
