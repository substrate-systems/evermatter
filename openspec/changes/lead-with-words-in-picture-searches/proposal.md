## Why

A person who limits a search to pictures and types a word that is written on one of them often does not get that picture first. The restriction lists every picture and raises the weight of picture similarity, and picture similarity cannot read. In the shared case `one-word`, a library of 60 pictures, the only picture with the word stands at place 8, behind seven unrelated photos.

## What Changes

- The setting `EVERMATTER_SEARCH_PICTURE_WORDS` switches all of the following. It is `off` by default, and a search then answers as before. Switching it on is a later step.
- In a hybrid search restricted to pictures, a picture whose own text holds every word of the query as a whole word leads. Hybrid is the default mode; keyword and vector searches keep their order.
- The next such picture and the next picture of the present order take turns. A picture with the words never falls, except behind another one that a rerank prefers, and a photo that shows what the query describes stays near the top, however many pictures hold a common word.
- A page that release withholds from the reader never counts as one that holds the words and never takes a turn. Its place in the word lanes and in the pool of a rerank can still move the order, as it can today.
- At the deadline of the call the look for the words stops, and the reply says so.
- When no picture holds the words, the order stays exactly as it is.
- A rerank scores the pictures that it scored before and, beside them, at most half a page of the next pictures that hold the words.
- Pictures of equal similarity rank by path. Until now the size of the library decided.
- The cases are JSON data that every engine can run.

Scores, weights and the chance band stay as they are. So does every search that is not restricted to pictures, except between pictures of equal similarity.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `search-lane-relevance`: a hybrid search restricted to pictures gives the lead to a picture whose own text holds the query's words, and equal similarities rank by path.
- `find-recall-efficiency`: a picture search that takes turns may give the reranker up to half a page more than three times the limit.

## Impact

A new module `picture_words.py`, the page walk of `find.py`, the pages to check in `find_candidates.py`, the sort of `clip_index.py`, the bound in `bounded_rerank.py`, and small text helpers in `bm25.py`, `preserve.py` and `media_readings.py`. No stored data, index or tool schema changes, and one setting is new. While the setting is on, an engine without the rule must hand such a search to Python, which is a requirement with its own task. The native engine needs the same rule before the setting is switched on by default.
