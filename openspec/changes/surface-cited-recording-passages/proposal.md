# Surface cited recording passages

## Why

A note can summarise a recorded talk and list the recording in its `sources` field. The recording's page holds a timed transcript, which can be in another language than the note. A person then searches for a moment that the summary left out. Default search returns the note and other pages, but not the recording. The recording shares no words with the query, and the preference for compiled notes lowers it further. Its best segment is often among the vector lane's candidates, so search finds the evidence and then drops it.

The existing transcript lift cannot help. It accepts only pages in the Sources tree, but recordings are media pages in the Evidence tree. Its passage check also refuses the multi-line segments that index a recording. When a recording does appear as a hit, its passage can start in the middle of a line. An agent can then read a time that belongs to other words.

## What Changes

- In default hybrid search, a recording that a top note lists in `sources` appears directly after that note. This happens only when the vector lane already retrieved the recording. A call places at most one recording.
- A passage from a timed audio or video page starts and ends on whole lines. Every line keeps its own time and speaker. `transcript_match_at` names a time that the passage shows.
- The retrieval explanation names the outcome of the new step: `inserted`, `cited_not_retrieved` or `skipped_deadline`.
- Search adds no score, threshold, encoding or index. The transcript lift for the Sources tree and its definition of a transcript stay as they are.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `passage-evidence` adds requirements for whole-line passages of timed recordings and for the step that places a cited recording. One more requirement keeps projected search as it is. The whole-line rule narrows the context window that `find-recall-efficiency` sets in "A hit on a long Source is one hit with its matched passage". That requirement's text does not change.

## Impact

- `src/evermatter/find.py` gets the step and its media page predicate. `src/evermatter/find_parts.py` gets the whole-line trim. `src/evermatter/retrieval_explain.py` records the outcome.
- Tests go in `tests/test_find_transcript_match.py`. The real-model incident replay set gets one case.
- No stored data, index, governed catalog or tool schema changes. Projected search under a governed projection keeps its ranking and passages.
- One user note.
