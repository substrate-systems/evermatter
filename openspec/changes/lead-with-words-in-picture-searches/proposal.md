## Why

A person who limits a search to pictures and types a word that is written on one of them often does not get that picture first. The restriction lists every picture and raises the weight of picture similarity, and picture similarity cannot read. In the shared case `one-word`, a library of 60 pictures, the only picture with the word stands at place 8, behind seven unrelated photos.

## What Changes

- In a search restricted to pictures, a picture whose own text holds every word of the query as a whole word leads.
- Such pictures and the other pictures take turns, so a photo that shows what the query describes stays near the top, however many pictures hold a common word.
- When no picture holds the words, the order stays exactly as it is.
- The cases are JSON data that every engine can run.

Scores, weights, the chance band and every search that is not restricted to pictures stay as they are.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `search-lane-relevance`: a search restricted to pictures gives an exact answer from a picture's own text the lead.

## Impact

A new module `picture_words.py`, the page walk of `find.py`, one collected map in `find_candidates.py`, and small text helpers in `bm25.py`, `preserve.py` and `media_readings.py`. No stored data, index, tool schema or setting changes. The native engine takes the same rule in the same pull request.
