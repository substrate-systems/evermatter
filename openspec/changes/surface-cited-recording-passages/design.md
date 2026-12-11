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
- An agent that stops after `recall_context` gets the recording's lines on the note that cites it, even when that note fused past the lead limit.

Out of scope: recordings that no compiled note lists, changes to the transcript lift, the governed projected path, the retrieve-inject hook's render, and translation. The proposal lists the deferred parts of the general defect.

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

### D7. Recall: where the step runs

`working_set.task_candidates` finds the recall leads, and `context_task.compile_context` serves them. The context catalogue keeps Evidence pages out of the leads (`vault.in_append_only_tree`), and this change keeps that rule. The recall policy admits Evidence pages (`recall_policy.is_recall_candidate`), so a recording's segments are rows of the resident recall matrix.

The dense reading (`_resident_vector_paths`) scores every row of that matrix with one product, then masks the scores to the catalogue's allowed pages. It now also keeps the unmasked scores for the request, beside the turn vector that it already keeps (`remember_turn_vector`). The step encodes nothing and scores no row a second time.

The step runs in `task_candidates` after fusion, where the leads are cut to the lead limit (`MAX_CANDIDATES`). It reads the turn's dense reading, or the focus's when the turn is empty. It runs only when that reading's state is `ready`. A restricted caller gets no dense reading, so the step does not run for it.

The evidence for this place: in a reproduced recall, the note that cites the recording ranked high in the dense reading and low in the keyword reading. It fused just past the lead limit. A step that only read the served leads would have served nothing.

### D8. Which recording qualifies

The step ranks the pages outside the allowed set by their best row's score. It keeps the first `depth` of them, the dense reading's own depth. It reads their media type from the lexical catalogue's stored ranking rows (`lexstore.eligibility_metadata_result` with `ordering_only`), in the snapshot of the lexical reading. So no page is read to find a recording. A candidate is a recording when its media type is in `media_engines.SPEECH_KINDS`.

A recording must pass the admission legs of a lead, except the catalogue's eligibility rule. These legs are the caller's view, the release filter, the store's indexability and `egress.quick_page_visible`. A stale row answers for nothing, as in the dense reading.

A recording qualifies when its best row clears `chance_band.semantic_band` at the dense reading's settings, and that row's segment holds a timed line. The band is computed over the admitted catalogue rows plus the rows of the admitted candidate recordings. This is the reading's own rule, applied as if those recordings were catalogue pages. A page that the caller may not read neither qualifies nor moves the band.

The step reads the segments of the cleared best rows in one read through the matrix's chunk proof, as search reads a selected chunk. It reads no page. A segment without a timed line would give a passage without a time, so its recording does not qualify.

### D9. Which note carries the passage

The step takes the qualifying recordings in score order. It asks the epistemic graph which pages name them in their `sources` field: the front-matter edges with origin `frontmatter` and anchor `sources`. A new helper beside `named_in_field` reads them in one query. The graph keys a link target by its path under the managed root, with `.md` supplied (`_page_rel`). So one key per recording matches a link by its vault path or by its path under the managed root, as `transcript_passages.cites_path` does. A bare file name does not match, as in search (D2).

A citing note counts only when it is in the allowed set and its page type ranks as compiled (`note_types.ranks_as_compiled`). The step reads that type from the same stored ranking rows. The first recording with such a note wins, and a call serves at most one passage.

If a citing note is among the leads, the passage rides the highest-ranked one. Otherwise the citing note whose best row scores highest joins the leads with the passage, at the end of the list. In a full list it takes the last place. The block then reports `lane_truncated`, and its diagnostics name the displaced lead. The recording itself never becomes a lead.

### D10. The passage and the room

`compile_context` projects the recording with a light `project_source`, which applies the admission legs again and records its version. `find_parts.matched_passage` then cuts the window that search would show for the best row's segment, which the step already read. So the window keeps whole timed lines and leaves out `provenance.withheld_spans`, as a search hit does.

Recall serves that window from its matched line on. The lines before it belong to the previous segment, and the reply's room is better spent on the lines that matched. The lead carries `recording_passage`:

- `ref`, `read_ref` and `title` of the recording;
- `at`, the matched line's time;
- `text`, whole timed lines, each with its time and its speaker label when present;
- `offset` and `length`, which count the recording's stored text.

The passage counts against the task-context allowance, as `item_line` renders it. Recall seats the carrying lead and the matched line right after the selected methods. The passage then grows by whole lines into the room that the leads, their methods and first links leave, before the other links. This follows the pattern of a selected method: its plain line takes its seat first, and its contract fills the room that is left. The block still lists leads in rank order.

The passage outranks the other leads because the step fires only when a recording clears the band and a note vouches for it. The passage then holds what the turn asks and the note leaves out. When even the matched line does not fit, the lead is served without the passage. The block reports `budget`, so `limits` says that more matched than the reply could hold.

The compact reply keeps `recording_passage` on its lead. The agenda change that is in flight edits `recall_summary.py`. This change adds the key to `ITEM_KEEP` after that change, or within it, by agreement.

### D11. Access and the final guard

The final guard rechecks the source version of each served lead. A lead that carries a passage passes only when its recording also passes the same light recheck. A failed recheck withholds the whole block, as a failed lead does. A deadline keeps the prefix of rechecked leads, so a lead and its passage stay together. `pin` keeps the recording's raw hash with the leads' hashes, and the reach of the reply adds the recording's path.

### D12. Visible outcome in recall

The task-context block carries `cited_recording.outcome`, which the compact reply moves to `diagnostics` with every other block field:

- `attached`: the passage rides a lead that discovery found.
- `brought_in`: the citing note joined the leads with the passage. `cited_recording.displaced` names the lead that it displaced, if any.
- `left_out`: the step chose a passage, and the reply did not hold its matched line, or the deadline stopped its lead's projection. The block reports `budget`.
- `none_qualified`: no admitted candidate recording cleared the band.
- `not_cited`: recordings qualified, and no allowed compiled note lists one by path.
- `read_failed`: the lexical catalogue, the graph, the segments or the recording could not be read, or the recording's window no longer holds a timed line. The block reports `lane_failed`.
- `dense_unavailable`: the turn has no `ready` dense reading. The reading's own state already reports why.
- `skipped_deadline`: the request deadline passed before the step's first read. The reply's `request_budget.skipped` names the step, so `limits` reports that time ran out.

The step adds no `limits` sentence. The existing reasons `budget`, `lane_truncated` and `lane_failed` fire the existing sentences. Agent-facing text stays on the lead, and the outcome stays in the diagnostics part.

## Scale

The store target is 20,000 pages. The bar is the public MCP latency bar on the `installed-live-warm` reference: p95 below one second. The step's cost does not grow with the vault or with a note's number of sources. It matches the links of selected notes against at most `limit` vector-lane pages in memory. It reads only listed pages within the rank gate that search did not select yet, so at most `limit` pages. Most searches read no page.

A paired latency run, before and after, measures the cost on a reference where the step fires: notes that list timed recordings, with queries that reach them through the vector lane. A generated reference without cited timed recordings proves nothing about the step's cost. The goldens comparison reports how often the step fires.

In recall, the step reuses the dense reading's scores. The pass that masks the rows to the allowed set also ranks the other pages by best row, so the rows are walked once. The step adds one band over the admitted rows plus the candidate recordings' rows, which costs what the reading's own band costs. It reads at most `depth` stored ranking rows, one graph query, one read of the cleared recordings' best segments, the ranking rows of the allowed citing notes, and the recording page for its projection and its passage. It runs only when the dense reading is `ready`. A paired latency run of `recall_context`, before and after, measures it on a reference where it fires.

## Risks

- **A placed recording pushes out a hit.** One placement per call bounds this, and the last returned hit gives way. The goldens comparison shows every change.
- **A weak vector match lands next to its note.** The rank gate admits only what a vector-mode search would return. The passage lets the agent judge it, and the explanation shows its similarity.
- **The trim removes context that an agent used.** The trim removes at most one partial line on each side. `read_memory` at the offset still opens the full text.
- **A note links its recording by bare file name.** The step does not match such a link. The note keeps its rank, and the recording behaves as today.
- **A weak match in recall displaces a lead.** The band, the citation and the compiled role bound it, and a call serves one passage. The displaced lead is named in the diagnostics, and `lane_truncated` reports it.
- **Many pages outside the catalogue outrank a recording.** The depth cut then leaves the recording out, and the outcome is `none_qualified`. The cut keeps the step's cost bounded.
- **The graph lags a note's new `sources` link.** The outcome is `not_cited` until the graph catches up, as for every graph reader.
- **The passage takes room from later leads.** Its matched line is one line, and the rest of the passage takes only the room that leads, methods and first links leave.
