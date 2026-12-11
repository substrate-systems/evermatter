# Design

## Context

- The vector lane ranks admitted pages by their best chunk and keeps its top candidates. The candidate bundle carries each candidate's best chunk and similarity in `chunk_text_by_path` and `vector_score_by_path`. A current index returns each chunk as a reference, and search reads the text only for selected hits.
- With semantic segments on, a timed audio or video page has chunks of several timed lines each. Each chunk starts with its first line's time.
- Fusion works on ranks. A page that only the vector lane ranks falls below pages that both lanes rank. `prefer_compiled` then lowers Sources further.
- `source_passage_preference` lifts a verified transcript into the neutral top three. It accepts only the Sources tree (`transcript_passages.is_source`) and per-turn chunks (`transcript_passages.match`).
- A hit on an audio or video page gets its passage from `_part_match` and `find_parts.passage_in`. The passage grows by `CONTEXT_CHARS` on each side and is trimmed to whole words, so it can open in the middle of a line.

## Goals

- A person who asks about a moment that a note's summary left out sees the recording beside the note, with lines and times.
- An agent quotes the right time, because every line in a passage shows its own time.
- The added cost of a search stays bounded and does not grow with the number of sources that a note lists.

Out of scope: recordings that no top note lists, changes to the transcript lift, the governed projected path, and translation.

## Decisions

### D1. A narrow predicate for recordings

The step accepts a page whose `media_type` is in `media_engines.SPEECH_KINDS` and whose extracted text holds timed lines. `SPEECH_KINDS` is the media pipeline's closed set of audio and video. The existing timed-line parser decides "timed", so no new threshold appears.

The step does not widen `transcript_passages.is_source`. That predicate has eight callers. Widening it would re-encode every timed recording page in the Evidence tree and change governed catalogs.

### D2. Only a recording that the vector lane already retrieved

The step reads the first three hits of the final order whose type ranks as compiled (`note_types.ranks_as_compiled`). For each note, it reads the `sources` field with the frontmatter link reading of `_cites_source`. It matches the links with `transcript_passages.cites_path`. Links in the note's body do not count, because the `sources` field is where a note names its evidence. A listed page qualifies when all of these hold:

- the vector lane retrieved it in this call, so it is in `vector_score_by_path`;
- it ranks below the note, or not at all;
- D1 accepts it.

The step reads its best segment with the same proof-bound chunk read that selected hits use. It reads at most four listed pages for each note, highest vector similarity first. It stops at the first placement.

The step adds no score, threshold, encoder call, candidate population or index. The vector lane's own cut decides which recordings are in reach, so the step never adds evidence that the search did not find. This follows the context-quality row of the agentic engineering roster: return the smallest citable evidence that answers the question.

### D3. Placement

The step runs after the transcript lift and before search cuts the reply to `limit`. It moves or inserts the recording directly after the first note that lists it. A call places at most one recording, so one note cannot fill the reply with its sources. A note in the last returned position does not trigger the step, because its recording would fall outside the reply.

The note's position decides the placement. Recordings do not join the neutral-top-three rule of the transcript lift.

The step runs only where the transcript lift may run. Today that is a hybrid search without an explicit `prefer_compiled` and outside the mixed result level. Both read one flag, so the two steps cannot drift apart.

### D4. The passage keeps whole timed lines

The recording's passage comes from the existing media path: `_part_match`, then `find_parts.passage_in`, with the located segment. For a timed audio or video page, `passage_in` then trims the grown window. It moves the start forward to the next timed line and the end back to the last line end. A semantic segment starts and ends on line boundaries, so the trim never cuts the segment.

When the window starts inside the matched line, the start moves back to that line's start. When the matched line alone passes `MAX_PASSAGE_CHARS`, the passage keeps today's cut. `offset` and `length` still count stored text.

The rule narrows the context window of "A hit on a long Source is one hit with its matched passage" in `find-recall-efficiency`. That requirement's text stays as it is, because a delta that restates it would add a new strict-validation warning for its length.

`transcript_match_at` takes the time of a line inside the passage. For a vector match, this is the first line of the matched segment. Otherwise it is the line that holds the query's anchor. This keeps the rule of the semantic video segments capability, and the passage then shows that time.

The trim applies to every timed audio or video hit on this path, not only to placed recordings. A start in the middle of a line misleads on any such hit. Untimed pages and projected search keep their passages. A Sources-tree transcript with a verified turn match keeps its turn passage.

### D5. Disclosure

The step reads only pages that the vector lane retrieved, and that lane ranks only pages admitted for the caller. The placed hit then passes the gates of any selected hit: recall policy, indexability, filters and eligibility. Its passage withholds the spans that the media path withholds today. It also withholds the spans that `egress.carrier_spans_for_caller` names for the caller, as the transcript passage does. A reader who may not read the recording gets no hit and no passage.

The step's outcome never depends on a page that the caller may not read. Such a page never reaches the vector lane, so its outcome equals the outcome for a page that the lane did not retrieve.

### D6. Visible outcome

When the step runs, the final ordering of the retrieval explanation names one outcome:

- `inserted`: a recording moved or entered the reply after its note, and that hit's ordering path names the step.
- `cited_not_retrieved`: the step ran and placed nothing. No listed page below its note was a timed recording that the vector lane retrieved and that verified.
- `skipped_deadline`: the request budget was spent before the step's first read.

The step checks the deadline with `request_budget.skipped_at_deadline`. So `budget.skipped` names the step in the reply, and the result cache does not keep that reply.

The step does not run, and names no outcome, when the transcript lift may not run. It also does not run when no compiled hit precedes the last returned position. A candidate that search cannot read at its published bytes is not placed. Search then reports incomplete retrieval, as it does for other hits.

No word list, vocabulary constant or special case decides anything in this step. The media kinds come from the media pipeline's closed set, and the note role comes from the type registry.

## Scale

The store target is 20,000 pages. The latency budget is the public MCP bar, `programme-public-warm`: p95 below one second. The step's cost does not grow with the vault or with a note's number of sources. The step matches a note's links against the vector lane's candidates in memory. It reads at most four listed pages for each of three notes, and only pages that the vector lane already returned. Most searches read no page, and a placement stops the step.

A paired latency run, before and after on the same generated reference, proves the budget. A test counts the pages that the step reads.

## Risks

- **A placed recording pushes out a hit.** One placement per call bounds this, and the last returned hit gives way. Compare the retrieval goldens before and after.
- **A weak vector match lands next to its note.** The vector lane's cut admits it, as it already admits it to fusion. The passage lets the agent judge it, and the explanation shows its similarity.
- **The trim removes context that an agent used.** The trim removes at most one partial line on each side. `read_memory` at the offset still opens the full text.
- **Projected search differs.** The governed projected path keeps its own lift and passages. Its passage banks cover only the Sources tree, and D1 keeps it so.
