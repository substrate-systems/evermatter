# Design

## Context

- The vector lane ranks admitted pages by their best chunk and keeps its top candidates, at most five times `limit` with a floor of fifty. The candidate bundle carries each candidate's best chunk and similarity. A current index returns each chunk as a reference, and search reads the text only for selected hits.
- With semantic segments on, a timed audio or video page has chunks of several timed lines each. Each chunk starts with its first line's time.
- Fusion works on ranks. A page that only the vector lane ranks falls below pages that two lanes rank. `prefer_compiled` then lowers Sources further.
- `source_passage_preference` lifts a verified transcript into the neutral top three. It accepts only the Sources tree (`transcript_passages.is_source`) and per-turn chunks (`transcript_passages.match`). It builds its candidate as an extra selected page and places it in `finish()`.
- Every hit on the ordinary path gets its passage from `_part_match`, `find_parts.matched_passage` and `find_parts.passage_in`. The passage grows by `CONTEXT_CHARS` on each side and is trimmed to whole words, so it can open in the middle of a line.

## Goals

- A person who asks about a moment that a note's summary left out sees the recording beside the note, with lines and times.
- An agent quotes the right time, because every line in a passage shows its own time.
- The added cost of a search stays bounded and does not grow with the number of sources that a note lists.

Out of scope: recordings that no top note lists, changes to the transcript lift, the governed projected path, and translation. The proposal lists the deferred parts of the general defect.

## Decisions

### D1. A narrow predicate for recordings

The step accepts a hit on a page whose `media_type` is in `media_engines.SPEECH_KINDS`, when the whole-line trim of D4 placed its passage on a timed line. `SPEECH_KINDS` is the media pipeline's closed set of audio and video. The existing timed-line parser decides "timed", so no new threshold appears.

The step does not widen `transcript_passages.is_source`. That predicate has eight callers. Widening it would re-encode every timed recording page in the Evidence tree and change governed catalogs.

### D2. Only a recording that a vector-mode search would return

A listed page qualifies only when its vector-lane rank is at most the call's `limit`. A vector-mode search with the same `limit` would return it. Presence among the lane's wider candidates is not enough, because that pool holds at least fifty pages.

The step reads a note's `sources` field with `epistemic_graph._frontmatter_links` alone, through a helper that `_cites_source` now shares for its front-matter half. `_cites_source` also reads body wikilinks for the lift; the step does not. It matches the links with `transcript_passages.cites_path`. Links in the note's body do not count, because the `sources` field is where a note names its evidence. Only path-form links match: the vault path or the path under the managed root, with or without `.md`. The vault's link resolver could also match a bare file name. That resolver may need a build that reads every page, and it can be warming in a managed service, so the step does not use it.

The step adds no score, threshold, encoder call, lane candidate or index. It only reorders evidence that a vector-mode search would return. It can still lift a weak vector match that fusion ranked low. The goldens comparison therefore reports how often the step fires, beside what it changes.

### D3. Where the recording is built and placed

At hit selection, after the transcript lift's extras, search looks for vector-lane pages within the rank gate that are not selected yet. It keeps those that a selected compiled page lists in `sources`, and that pass the same selection checks as any hit. It adds each one that is an audio or video page through `extra_paths`, exactly as the lift adds its transcripts. Each one then gets a normal hit, with its chunk read, its passage and its unit-predicate annotation.

`finish()` takes every extra out of the reranked order, as the lift does today. After the lift, it reads the first three compiled hits among the returned positions before the last. A reply with a reranker holds up to three times `limit` hits, so a later note would place a recording that the cut drops. For each note in order, it takes the listed recordings within the gate, in vector-rank order. It places the first one that ranks below the note directly after it, and stops. A call places at most one recording, so one note cannot fill the reply with its sources.

The recording goes after its note, while the lift may put a transcript above its summary. The lift moves evidence that already ranks in the neutral top three on its own. This step adds evidence that only the note vouches for, so the note keeps its rank.

The step runs only where the transcript lift may run. Today that is a hybrid search without an explicit `prefer_compiled` and outside the mixed result level. Both read one flag, so the two steps cannot drift apart. This change leaves the projected path unchanged.

### D4. The passage keeps whole timed lines

`find_parts.passage_in` gets an explicit `whole_lines` argument, off by default. Only `matched_passage`, which serves the ordinary path, turns it on. The projected callers of `passage_in` therefore return exactly what they return today.

With `whole_lines`, the trim reads the text near the match with the timed-line parser (`transcript_passages.timed_lines`, over `semantic_segments.TIMED_LINE_RE`). The matched line is the last timed line that starts at or before the match. For a located vector chunk, the match is the chunk's start. Otherwise it is the query's anchor. When the grown window passes `MAX_PASSAGE_CHARS` and today's cut keeps the query's first match, the match is that place, so the trim never drops what the cut kept. The passage then starts at the first timed line inside the grown window, or at the matched line when the window starts inside it. It ends at the end of the matched line, or at a later line end inside the window, so it always holds the whole matched line, even when that line runs past the window. When the matched line alone passes `MAX_PASSAGE_CHARS`, or no timed line holds the match, the passage keeps today's cut. `offset` and `length` still count stored text.

The media type does not gate the trim. A Sources-tree timed text transcript whose turn match does not verify gets whole lines too. A start in the middle of a line misleads on any timed text.

On an audio or video hit, `transcript_match_at` takes the matched line's time from the trim. This keeps the rule of the semantic video segments capability: a vector match names the first line of its segment. The passage then shows that time. Pages outside audio and video keep no `transcript_match_at`.

The rule narrows the context window of "A hit on a long Source is one hit with its matched passage" in `find-recall-efficiency`. That requirement's text stays as it is, because a delta that restates it would add a new strict-validation warning for its length.

### D5. Disclosure

The step reads only pages within the vector lane's rank gate, and that lane ranks only pages admitted for the caller. The extra passes the gates of any selected hit: recall policy, indexability, filters and eligibility. Its passage is cut by `matched_passage`, as every ordinary hit's passage is, so it leaves out the same `withheld` spans as any hit for that caller: `provenance.withheld_spans`. A reader who may not read the recording gets no hit and no passage.

The step's outcome never depends on a page that the caller may not read. Such a page never reaches the vector lane, so its outcome equals the outcome for a page outside the rank gate.

### D6. Visible outcome

When the step may run, `final_ordering.cited_recording.outcome` in the retrieval explanation names one outcome:

- `inserted`: a recording moved or entered the reply after its note, and that hit's ordering path names the step.
- `already_shown`: a qualifying recording already ranks above its note or directly after it, so the order stays.
- `cited_not_retrieved`: a candidate note lists pages, and none of them is a timed recording within the rank gate that search could show.
- `none_listed`: no candidate note lists a page in its `sources` field. This depends only on the notes' own fields.
- `skipped_deadline`: the request deadline passed before the step's first read.

The retrieval explanation exists only for a call with `explain`. Ordinary calls do not build it (`RetrievalTrace`), so the outcome is a diagnostic and never reaches an agent's ordinary reply.

The step checks the deadline with `request_budget.skipped_at_deadline` before its first page read. So `budget.skipped` names the step in the reply, and the result cache does not keep that reply.

No word list, vocabulary constant or special case decides anything in this step. The media kinds come from the media pipeline's closed set, and the note role comes from the type registry.

## Scale

The store target is 20,000 pages. The bar is the public MCP latency bar on the `installed-live-warm` reference: p95 below one second. The step's cost does not grow with the vault or with a note's number of sources. It matches the links of selected notes against at most `limit` vector-lane pages in memory. It reads only listed pages within the rank gate that search did not select yet, so at most `limit` pages. Most searches read no page.

A paired latency run, before and after, measures the cost on a reference where the step fires: notes that list timed recordings, with queries that reach them through the vector lane. A generated reference without cited timed recordings proves nothing about the step's cost. The goldens comparison reports how often the step fires.

## Risks

- **A placed recording pushes out a hit.** One placement per call bounds this, and the last returned hit gives way. The goldens comparison shows every change.
- **A weak vector match lands next to its note.** The rank gate admits only what a vector-mode search would return. The passage lets the agent judge it, and the explanation shows its similarity.
- **The trim removes context that an agent used.** The trim removes at most one partial line on each side. `read_memory` at the offset still opens the full text.
- **A note links its recording by bare file name.** The step does not match such a link. The note keeps its rank, and the recording behaves as today.
