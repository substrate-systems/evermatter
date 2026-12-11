# Surface cited recording passages

## Why

A note can summarise a recorded talk and list the recording in its `sources` field. The recording's page holds a timed transcript, which can be in another language than the note. A person then searches for a moment that the summary left out. Default search returns the note and other pages, but not the recording. The recording shares no words with the query, so only the vector lane ranks it, and fusion puts it below pages that two lanes rank. The preference for compiled notes lowers it further. Its best segment can rank high in the vector lane and still miss the reply.

The existing transcript lift cannot help. It accepts only pages in the Sources tree, but recordings are media pages in the Evidence tree. Its passage check also refuses the multi-line segments that index a recording. When a recording does appear as a hit, its passage can start in the middle of a line. An agent can then read a time that belongs to other words.

## What Changes

- In default hybrid search, a recording that a top note lists in `sources` appears directly after that note. The recording must rank within the call's `limit` in the vector lane, so a vector-mode search with the same `limit` would return it. A call places at most one recording.
- On the ordinary search path, a passage whose match falls in a timed line starts and ends on whole lines. Every line keeps its time, and its speaker label when present. On an audio or video hit, `transcript_match_at` names the matched line, which the passage shows.
- The retrieval explanation names the outcome of the new step. Ordinary calls do not build that explanation, so the outcome is a diagnostic for maintainers and not part of what an agent reads.
- Search adds no score, threshold, encoding or index. The transcript lift for the Sources tree and its definition of a transcript stay as they are. This change leaves projected search under a governed projection unchanged.

## Deferred

- A recording that no note lists, and a Source in another language than the query, still fuse low: a page that only the vector lane ranks loses to pages that two lanes rank. This change helps only where a note vouches for the recording.
- `lexical_visibility` withholds a lexical vote only from a page in another letter script than the dense lead. A query whose answer is in another language with the same script gets no such help.
- `recall_context` does not serve recordings in the Evidence tree. The recall programme owns that path.
- A projected passage can still start in the middle of a timed line, because this change leaves the projected path as it is.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `passage-evidence` adds requirements for whole-line passages, for the time of a recording match, and for the step that places a cited recording. The whole-line rule narrows the context window that `find-recall-efficiency` sets in "A hit on a long Source is one hit with its matched passage". That requirement's text does not change.

## Impact

- `src/evermatter/find_parts.py` gets the whole-line trim as an explicit argument of `passage_in`. Only the ordinary path's `matched_passage` passes it.
- `src/evermatter/find.py` builds and places the cited recording. `src/evermatter/find_results.py` takes a recording's time from its passage. `src/evermatter/retrieval_explain.py` records the outcome.
- Tests go in a new module beside `tests/test_find_transcript_match.py`. The real-model incident replay case `rainwater-recollection-reports-the-recordings-passage-with-time-and-label` covers the incident end to end.
- No stored data, index, governed catalog or tool schema changes.
- One user note.
