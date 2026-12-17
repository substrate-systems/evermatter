# Surface cited recording passages

## Why

A note can summarise a recorded talk and list the recording in a source field, such as `sources` or `evidence`. The recording's page holds a timed transcript, which can be in another language than the note. A person then searches for a moment that the summary left out. Default search returns the note and other pages, but not the recording. The recording shares no words with the query, so only the vector lane ranks it, and fusion puts it below pages that two lanes rank. The preference for compiled notes lowers it further. A transcript in another language than the query also ranks low in the vector lane itself, below pages written in the query's language, so even its best segment can rank far outside the reply.

The existing transcript lift cannot help. It accepts only pages in the Sources tree, but recordings are media pages in the Evidence tree. Its passage check also refuses the multi-line segments that index a recording. When a recording does appear as a hit, its passage can start in the middle of a line. An agent can then read a time that belongs to other words.

`recall_context` has the same gap. Its context catalogue keeps Evidence pages out of the leads, and its dense reading scores only catalogue pages. So the segment that holds the moment never reaches the reply. The note that cites the recording can also fuse just past the lead limit, because the keyword reading ranks it low. An agent that stops after recall then gets other notes, and never the moment.

## What Changes

- In default hybrid search, a recording that a top note lists in a source field appears directly after that note, whatever its rank among all pages, when its best line beats chance (next point). A call places at most one recording.
- On the ordinary search path, a passage whose match falls in a timed line starts and ends on whole lines. Every line keeps its time, and its speaker label when present. On an audio or video hit, `transcript_match_at` names the matched line, which the passage shows.
- The retrieval explanation names the outcome of the new step. Ordinary calls do not build that explanation, so the outcome is a diagnostic for maintainers and not part of what an agent reads.
- A listed recording qualifies when its best line beats chance for the rows of that note's own audio and video pages. The rows that the search scored for the query calibrate chance, at the ranking configuration's existing alpha. Search adds no encoding or index. The transcript lift for the Sources tree and its definition of a transcript stay as they are. This change leaves projected search under a governed projection unchanged.
- In `recall_context`, a compiled lead's own recording qualifies by the same chance test, and that lead then carries the passage. Otherwise a recording that the caller may read can qualify by the dense reading's own threshold, if its best row also ranks within the lead limit. A compiled page must list it by path in a source field. Recall then serves the recording's passage on that page's lead, or on the selected method that serves that lead in its place. If the page is not a lead, it joins the leads, in the last place when the list is full. A call serves at most one passage, and recordings never become leads.
- The recall passage starts at the matched line, keeps whole timed lines and counts against the reply's room. It names its transcript engine, speaker check and language as the recording's page records them. When its matched line does not fit, `limits` says so through the existing reasons. The block's diagnostics name the step's outcome and each lead that the passage displaced.

## Deferred

- A recording that no note lists, and a Source in another language than the query, still fuse low: a page that only the vector lane ranks loses to pages that two lanes rank. This change helps only where a note vouches for the recording.
- `lexical_visibility` withholds a lexical vote only from a page in another letter script than the dense lead. A query whose answer is in another language with the same script gets no such help.
- Recall serves no passage from a recording that no compiled page lists by path, or from a timed text Source.
- On the disk-scoring profile of a Cloud cell (`service-v1`), no resident matrix scores the query, so chance cannot be calibrated and neither surface places a cited recording. A local service scores from a resident matrix.
- The retrieve-inject hook still renders a recall lead without its passage. That hook defaults off and has its own render contract, which keeps whole items only.
- A projected passage can still start in the middle of a timed line, because this change leaves the projected path as it is.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `passage-evidence` adds requirements for whole-line passages, for the time of a recording match, and for the step that places a cited recording. The whole-line rule narrows the context window that `find-recall-efficiency` sets in "A hit on a long Source is one hit with its matched passage". That requirement's text does not change.
- `context-activation` adds requirements for the cited recording passage in recall: which recording qualifies, which lead carries it, its lines, its room, its access and its outcome. No existing requirement changes.

## Impact

- `src/evermatter/find_parts.py` gets the whole-line trim as an explicit argument of `passage_in`. Only the ordinary path's `matched_passage` passes it.
- `src/evermatter/find.py` builds and places the cited recording. `src/evermatter/find_results.py` takes a recording's time from its passage. `src/evermatter/retrieval_explain.py` records the outcome.
- Tests go in a new module beside `tests/test_find_transcript_match.py`. The real-model incident replay case `rainwater-recollection-reports-the-recordings-passage-with-time-and-label` covers the incident end to end.
- `src/evermatter/chance_band.py` exposes the threshold that its band applies. `src/evermatter/working_set.py` keeps the dense reading's scores and threshold for the request, and runs the recall step after fusion. `src/evermatter/epistemic_graph.py` gets a reverse lookup of the pages that name a page in a front-matter field, beside `named_in_field`.
- `src/evermatter/recall_recording.py` is new. It chooses the recording and the page that carries its passage, and seats the passage in the reply's room. `src/evermatter/served_context.py` records the recording. `src/evermatter/governance/egress.py` counts a passage as a task connection, so only a caller with full source access gets one.
- `src/evermatter/context_task.py` cuts the recall passage, seats it in the reply's room and rechecks the recording at the final guard. `src/evermatter/recall_summary.py` keeps the lead's `recording_passage` in the compact reply. This change adds only that one key to the file.
- The `recall_context` reply gains one lead field and one diagnostics field. No stored data, index or governed catalog changes.
- One user note covers search and recall.
