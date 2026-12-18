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
- The added cost of a search stays bounded: no second scan, one batched read of the listed pages' stored rows, and the rows of the listed recordings only.
- An agent that stops after `recall_context` gets the recording's lines on the note that cites it, even when that note fused past the lead limit.

Out of scope: recordings that no compiled note or page lists, changes to the transcript lift, the governed projected path, the retrieve-inject hook's render, and translation. The proposal lists the deferred parts of the general defect.

## Decisions

### D1. A narrow predicate for recordings

The step accepts a hit on a page whose `media_type` is in `media_engines.SPEECH_KINDS`, when the whole-line trim of D4 placed its passage on a timed line. `SPEECH_KINDS` is the media pipeline's closed set of audio and video. The existing timed-line parser decides "timed", so no new threshold appears.

The step does not widen `transcript_passages.is_source`. That predicate has eight callers. Widening it would re-encode every timed recording page in the Evidence tree and change governed catalogs.

### D2. A listed recording whose best line beats chance

The note vouches for the recordings that it lists, so the step scores them whatever their rank in the vector lane. A global rank is the wrong test: a transcript in another language than the query ranks below every page written in the query's language. A line can lead its own recording's rows and still rank far below the vector lane's depth among all pages, so a gate on that rank (this decision's first version) cannot fire for such a recording.

The step scores the rows of each note's listed audio and video pages with the query vector that the lane already encoded. It scores by bisection in the resident matrix (`EmbeddingIndex.best_chunks`, over `PageScorer`), under the lane's own allowed set, withheld pages, stale rows and `named_pages` cut, so it adds no second scan. The media type comes from the listed pages' stored ranking rows, in one batched read, so no listed page is read to learn it. A listed page qualifies when its best row beats chance. The floor is `chance_band.chance_floor`: the median and MAD of the rows that the lane's own scan scored for the query calibrate chance. The number of rows of that note's own audio and video pages sets the correction for picking their best. Each note is tested on its own, so rows of other notes or of listed documents do not raise its level. `semantic_band` uses the same rule with the whole population as its choices. The step uses the ranking configuration's `working_set_semantic_alpha`, so no cosine and no new knob appears. With fewer choices the level is lower, so the step can admit a line that the corpus-wide band rejects.

The floor tests how far a recording's best line stands above what the query scores against the corpus at large. The recording's rows are not random draws from that corpus: a recording on the note's topic clears the floor for many on-topic questions, far more often than alpha. The goldens report how often the step fires. Testing up to three notes in search, or every lead in recall, each on its own, adds to that rate.

In search the population is every admitted row that the lane's scan scored; in recall it is every row that the dense reading scored (D8a). It is not the listed rows alone: rows of related recordings raise their own median, so a floor calibrated on them alone may fail to separate a question about a recorded moment from a question on the note's subject. The tests of task 7.3 pin the mechanism; the check after release (task 7.4) tests the floor on real questions through the shipped code.

When no resident matrix scan scored the lane's population, or that matrix holds no durable row proofs, chance is unknown. The step then keeps the rule it first shipped with: a listed recording qualifies when the vector lane ranks it within the call's `limit`. This covers the disk-scoring profile of a Cloud cell (`service-v1`), a building index and a stand-in provider, which keep the shipped behaviour; there a recording in another language than the question rarely ranks high enough.

The step reads a note's source fields with `epistemic_graph.source_links`, which `_cites_source` now shares for its front-matter half. A source field is a front-matter field that the core relation registry binds, from the page, to a relation with the `sources` behaviour, such as `sources` or `evidence` (`epistemic_graph.source_fields`). No field name is fixed in code. `_cites_source` also reads body wikilinks for the lift; the step does not. It matches the links with `transcript_passages.cites_path`. Links in the note's body do not count, because the source fields are where a note names its evidence. Only path-form links match: the vault path or the path under the managed root, with or without `.md`. The vault's link resolver could also match a bare file name. That resolver may need a build that reads every page, and it can be warming in a managed service, so the step does not use it.

The step adds no encoder call, matrix scan, lane candidate or index. The lane's own scan hands over the scores that calibrate chance. The goldens comparison reports how often the step fires, beside what it changes.

### D3. Where the recording is built and placed

At hit selection, after the transcript lift's extras, search scores the pages that the selected compiled pages list in a source field (D2). It reads every selected compiled page, not only the first three, because the rerank in `finish()` can lift any of them into the first three; the selected rows bound the count. For each note in order, it takes the best-scoring listed audio or video page whose best row beats chance for that note (D2) and that passes the same selection checks as any hit. It adds that page through `extra_paths`, exactly as the lift adds its transcripts, with the scored row as its chunk. It then gets a normal hit, with its chunk read, its passage and its unit-predicate annotation. A chosen recording that is already a selected hit is not built again.

`finish()` takes every extra out of the reranked order, as the lift does today. After the lift, it reads the first three compiled hits among the returned positions before the last. A reply with a reranker holds up to three times `limit` hits, so a later note would place a recording that the cut drops. For each note in order, it takes the chosen recordings that it lists, best score first. It places the first one that ranks below the note directly after it, and stops. A call places at most one recording, so one note cannot fill the reply with its sources.

The recording goes after its note, while the lift may put a transcript above its summary. The lift moves evidence that already ranks in the neutral top three on its own. This step adds evidence that only the note vouches for, so the note keeps its rank.

The step runs only where the transcript lift may run. Today that is a hybrid search without an explicit `prefer_compiled` and outside the mixed result level. Both read one flag, so the two steps cannot drift apart. This change leaves the projected path unchanged.

### D4. The passage keeps whole timed lines

`find_parts.passage_in` gets an explicit `whole_lines` argument, off by default. Only `matched_passage`, which serves the ordinary path, turns it on. The projected callers of `passage_in` therefore return exactly what they return today.

With `whole_lines`, the trim reads the text near the match with the timed-line parser (`transcript_passages.timed_lines`, over `semantic_segments.TIMED_LINE_RE`). The matched line is the last timed line that starts at or before the match. For a located vector chunk, the match is the chunk's start. Otherwise it is the query's anchor. When the grown window passes `MAX_PASSAGE_CHARS` and today's cut keeps the query's first match, the match is that place, so the trim never drops what the cut kept. The passage then starts at the first timed line inside the grown window, or at the matched line when the window starts inside it. It ends at the end of the matched line, or at a later line end inside the window, so it always holds the whole matched line, even when that line runs past the window. When the matched line alone passes `MAX_PASSAGE_CHARS`, or no timed line holds the match, the passage keeps today's cut. `offset` and `length` still count stored text.

The media type does not gate the trim. A Sources-tree timed text transcript whose turn match does not verify gets whole lines too. A start in the middle of a line misleads on any timed text.

On an audio or video hit, `transcript_match_at` takes the matched line's time from the trim. This keeps the rule of the semantic video segments capability: a vector match names the first line of its segment. The passage then shows that time. Pages outside audio and video keep no `transcript_match_at`.

The rule narrows the context window of "A hit on a long Source is one hit with its matched passage" in `find-recall-efficiency`. That requirement's text stays as it is, because a delta that restates it would add a new strict-validation warning for its length.

### D5. Disclosure

The step scores a listed page only within the vector lane's allowed set, and through the resident matrix's own masks for withheld pages, stale rows and the `named_pages` cut, so it scores only pages admitted for the caller. The extra passes the gates of any selected hit: recall policy, indexability, filters and eligibility. Its passage is cut by `matched_passage`, as every ordinary hit's passage is, so it leaves out the same `withheld` spans as any hit for that caller: `provenance.withheld_spans`. A reader who may not read the recording gets no hit and no passage.

The step's outcome never depends on a page that the caller may not read. Such a page is never scored, so its outcome equals the outcome for a page that matches only by chance.

### D6. Visible outcome

When the step may run, `final_ordering.cited_recording.outcome` in the retrieval explanation names one outcome:

- `inserted`: a recording moved or entered the reply after its note, and that hit's ordering path names the step.
- `already_shown`: a qualifying recording already ranks above its note or directly after it, so the order stays.
- `cited_not_retrieved`: a candidate note lists pages, and none of them is a timed recording that qualifies and that search could show.
- `none_listed`: no candidate note lists a page in a source field. This depends only on the notes' own fields.
- `skipped_deadline`: the request deadline passed before the step's first read.
- `read_failed`: reading the listed pages' stored rows, or scoring the listed recordings' rows, raised an error, for example while the catalogue warms, and the shipped rank rule (D2), which needs neither, finds no qualifying recording either. When that rule finds one, the outcome is its own. The `python` lexical backend has no catalogue, so the step takes the shipped rank rule there without a failed read. Two other cases are not `read_failed`. A lane that scored no resident matrix, or whose matrix holds no durable row proofs, leaves chance unknown, and the step takes the shipped rank rule (D2), with the same outcomes. A qualifying recording whose indexed segment cannot be read is not built; search reports incomplete retrieval, and the outcome is `cited_not_retrieved`.

A recording qualifies under D2's rule for the profile: its best line beats chance where chance can be measured, and otherwise the vector lane ranks it within the call's `limit`. The outcomes are the same on both. A placed recording's ordering path reports its `similarity` under the first rule and its `vector_rank` under the second.

The retrieval explanation exists only for a call with `explain`. Ordinary calls do not build it (`RetrievalTrace`), so the outcome is a diagnostic and never reaches an agent's ordinary reply.

The step checks the deadline with `request_budget.skipped_at_deadline` before its first read. So `budget.skipped` names the step in the reply, and the result cache does not keep that reply.

No word list, vocabulary constant or special case decides anything in this step. The media kinds come from the media pipeline's closed set, and the note role comes from the type registry.

### D7. Recall: where the step runs

`working_set.task_candidates` finds the recall leads, and `context_task.compile_context` serves them. The context catalogue keeps Evidence pages out of the leads (`vault.in_append_only_tree`), and this change keeps that rule. The recall policy admits Evidence pages (`recall_policy.is_recall_candidate`), so a recording's segments are rows of the resident recall matrix.

The dense reading (`_resident_vector_paths`) scores every row of that matrix with one product, then masks the scores to the catalogue's allowed pages. It now keeps the unmasked scores and the threshold for the request. The step encodes nothing. It scores a second time only the rows of the citing pages, to choose among them.

The step runs in `task_candidates` after fusion, where the leads are cut to the lead limit (`MAX_CANDIDATES`). It reads the turn's dense reading, or the focus's when the turn is empty. It runs whenever that reading produced scores. Its stale rows are already left out, so a `lane_failed` state that a stale page elsewhere caused does not stop the step. A restricted caller gets no dense reading, so the step does not run for it.

Like the other lanes, the step runs under `request_budget.leaving` with the projection reserve of the leads found so far, and under `lexstore.stopping_at_budget`.

The evidence for this place: in a reproduced recall, the note that cites the recording ranked high in the dense reading and low in the keyword reading. It fused just past the lead limit. A step that only read the served leads would have served nothing.

### D8a. A lead's own recording comes first

Before the dense-reading test of D8, the step reads the source fields of every compiled lead that the turn slice does not serve, in lead order, from the page cache that discovery's other readers use. That cache still reads and hashes each lead file's bytes, and saves only the parse. It keeps the listed pages that pass a lead's admission legs, except catalogue eligibility, and whose stored ranking rows name an audio or video page. It scores their rows through the resident matrix (`PageScorer.best_rows`), by bisection, with no new product. A lead's best recording qualifies when its best row beats chance for that lead's own recordings' rows, as in D2. Every row of the resident matrix that the reading scored calibrates chance, as the lane's admitted rows do in search, and the rows of that lead's own recordings set the correction. The catalogue rows alone would not do: they leave out the recordings' own kind of row, so their median can sit higher. A floor calibrated on the catalogue's kind of rows can keep out a question about a recorded moment that every row admits. The step serves only a caller with full source access (D11), which may read every row. The first lead in order that lists a qualifying recording carries its best-scoring one, and the outcome is `attached`. The passage rides the lead in place, so a lower lead moves nothing above it, and the lead limit bounds the reads. D8 and D9 then apply only when no lead's recording qualifies: they still bring in a citing page that fused past the lead limit.

A citing note can be the first lead while its recording ranks far outside the lead limit; D8 alone then serves nothing.

### D8. Which recording qualifies

The step uses the reading's own threshold. `chance_band.semantic_threshold` returns the level that `semantic_band` applies, computed over the admitted catalogue rows alone. A recording row is tested against that same level, so it neither moves the threshold nor gets a band of its own. When the admitted rows are too few to calibrate a threshold, the outcome is `dense_unavailable`.

The step lists the pages outside the allowed set whose best row clears the threshold. On most calls no such page exists, and the step reads nothing. It applies the admission legs of a lead first, except the catalogue's eligibility rule. These legs are the caller's view, the release filter and the store's indexability, all path tests. A stale row answers for nothing, as in the dense reading.

A recording must also rank within the lead limit: a page that no lead vouches for must earn its place against the leads. Its rank counts the admitted catalogue pages and the admitted recordings whose best row scores higher. So the step reads stored ranking rows (`lexstore.eligibility_metadata_result` with `ordering_only`) only for admitted outside pages that fewer than `MAX_CANDIDATES` catalogue pages outrank. A candidate is a recording when its stored media type is in `media_engines.SPEECH_KINDS`. No page is read to find a recording. The step reads ranking rows for at most the lexical lane's candidate depth of such pages, best first, to bound the read. A recording behind that many admitted outside pages does not qualify, and the outcome is `none_qualified`.

### D9. Which page carries the passage

The step takes the qualifying recordings in score order. It asks the epistemic graph which pages name them in a source field (D2): the front-matter edges with origin `frontmatter` and that field as anchor. A new helper beside `named_in_field` reads them, one query per source field. The graph keys a link target by its path under the managed root, with `.md` supplied (`_page_rel`). So one key per recording matches a link by its vault path or by its path under the managed root, as `transcript_passages.cites_path` does. A bare file name does not match, as in search (D2).

A citing page counts only when it is in the allowed set, the turn slice does not serve it, and its page type ranks as compiled (`note_types.ranks_as_compiled`). That role covers compiled notes and entity pages. The step reads the page type from the stored ranking rows. The first recording with such a page wins, and a call serves at most one passage.

If a citing page is among the leads, the passage rides the highest-ranked one. If the method-fit judgment selects a citing page, its method item carries the passage instead, because that item replaces the lead. Otherwise the citing page whose best row scores highest joins the leads with the passage, at the end of the list. In a full list it takes the last place. The block then reports `lane_truncated`, and `cited_recording.displaced` names the displaced lead. The recording itself never becomes a lead.

The turn slice is another block with its own guard, so its items carry no passage. When the slice serves every citing page, the outcome is `left_out`.

A long recording's stored text can split into part pages. The step does not map a part page's row to its parent recording, so a match there serves no passage.

### D10. The passage and the room

`compile_context` projects the recording with a light `project_source`, which applies the admission legs again and records its version. It reads the best row's segment text through the matrix's chunk proof, as search reads a selected chunk. That is a read of the vector store, not of the transcript. `find_parts.passage_in` with `whole_lines` then cuts the window once, from the projected body that the projection already read. It reads the whole lines from the passage bound before the segment's first timed line to the passage bound after the segment's end, because locating the segment over a whole long transcript costs time that grows with the recording. When the recording's text does not hold that first line, it reads the whole text. It leaves out `provenance.withheld_spans`, as a search hit does. A window without a timed matched line gives no passage, and the outcome is `left_out`.

Recall serves that window from its matched line on. The lines before it belong to the previous segment, and the reply's room is better spent on the lines that matched. The carrier gets `recording_passage`:

- `ref`, `read_ref` and `title` of the recording;
- `at`, the matched line's time;
- `text`, whole timed lines, each with its time and its speaker label when present;
- `offset` and `length`, which count the recording's stored text, and `complete`;
- `extracted_by`, `speaker_verification` and `asr_language` as the recording's front matter holds them, when present;
- `reason`, one sentence that says the lines come from the cited recording's machine transcript.

The sentence rides the passage, not the lead's `reason`, because the compact reply keeps the passage and drops a lead's `reason`.

The passage counts against the task-context allowance, which already excludes the room that other blocks reserve. Recall seats the carrier and the matched line right after the selected methods, whose contracts have already taken their room. The matched line is cut with the existing line cutter (`_cut_lines`) to the size of its carrier without the passage, and then `complete` is false. So the matched line can push out about one lead. The passage then grows by whole lines into the room that the leads, their methods and first links leave, before the other links. So a long contract on the carrying method can leave no room for the matched line, and the outcome is then `left_out`. The block still lists leads in rank order.

The passage outranks the other leads, though not the selected methods' contracts, because the step fires only when a compiled page vouches for a recording whose best line beats chance (D8a), or that clears the reading's threshold within the lead limit (D8). The passage then holds what the turn asks and the page leaves out. `cited_recording.evicted` names each lead that the room did not hold while the passage was seated. When even the cut matched line does not fit, no item carries the passage, the outcome is `left_out`, and the block reports `budget`. So `limits` says that more matched than the reply could hold.

The compact reply keeps `recording_passage` on its item through `recall_summary.ITEM_KEEP`. Without that key, the compact reply drops the passage and keeps only the outcome in its diagnostics part.

### D11. Access and the final guard

The egress serves task connections only to a caller with full source access, and a passage is one. So the step runs only for such a caller. The final guard rechecks the source version of each served item. An item that carries a passage passes only when its recording also passes the same light recheck. A failed recheck withholds the whole block, as a failed lead does. Under the deadline, the guard keeps the rechecked prefix: an item and its passage stay only when both rechecks passed, and otherwise both drop. `pin` keeps the recording's raw hash with the leads' hashes. The reach of the reply and the served context both record the recording's path, so a later read of it counts as a read of served context.

### D12. Visible outcome in recall

The task-context block carries `cited_recording.outcome` whenever the step ran, and the compact reply moves it to `diagnostics` with every other block field. A caller without full source access gets no dense reading, so its block has no `cited_recording` field. The outcomes:

- `attached`: the passage rides a lead that discovery found, or the method item that replaced it.
- `brought_in`: the citing page joined the leads with the passage. `cited_recording.displaced` names the lead that it displaced, if any. The page keeps its place when the room or the projection's deadline later leaves its passage out, because its cited recording matched the turn and its source fields lead to that recording. The outcome is then `left_out`, and `displaced` stays in the report. A failed read gives `read_failed` instead. At the final guard, a page and its passage stay or drop together (D11).
- `left_out`: the step chose a recording, and no served item carries its passage. The turn slice serves every citing page, the window holds no timed line, the room cannot hold the cut matched line, or the deadline stopped the carrier's projection. The block reports `budget` when room or time was short.
- `none_qualified`: no admitted recording cleared the threshold within the lead limit.
- `not_cited`: recordings qualified, and no allowed compiled page lists one by path.
- `read_failed`: the lexical catalogue, the graph, the segment or the recording could not be read. The block reports `lane_failed`.
- `dense_unavailable`: the dense reading produced no scores, or too few admitted rows to calibrate its threshold. The reading's own state reports why.
- `skipped_deadline`: the request deadline stopped the step before it chose a recording. This includes a deadline that stopped the dense reading. The reply's `request_budget.skipped` names the step, so `limits` reports that time ran out.

The step adds no `limits` sentence. The existing reasons `budget`, `lane_truncated` and `lane_failed` fire the existing sentences. Agent-facing text stays on the carrier, and the outcome stays in the diagnostics part.

## Scale

The store target is 20,000 pages. The bar is the public MCP latency bar on the `installed-live-warm` reference: p95 below one second. The step runs when a selected compiled page lists a page, which compiled notes often do. It then reads the listed pages' stored ranking rows in one batch. It scores the rows of the listed audio and video pages by bisection, and it takes the floor's median and MAD from the lane's own scan, one pass over its scores. It builds a hit for at most one recording for each selected compiled page: up to `limit` pages without a reranker and up to three times `limit` with one, where the rule that first shipped built at most `limit`. The paired latency run (tasks 5.7 and 7.5) includes a reranked call whose selected pages all list recordings.

A paired latency run, before and after, measures the cost on a reference where the step fires: notes that list timed recordings, with queries that reach them through the vector lane. A generated reference without cited timed recordings proves nothing about the step's cost. The goldens comparison reports how often the step fires.

In recall, the lead pass (D8a) runs on every call that has a dense reading, for a caller with full source access. It reads up to the lead limit of lead files through the page cache, the ranking rows of their listed pages in one batch, and the rows of the listed recordings by bisection. The paired latency run covers it (task 7.5). The step reuses the dense reading's scores and threshold. Listing the outside pages that clear the threshold costs one pass over the cleared rows. On most calls none clears, and the step reads nothing more. Otherwise it reads the stored ranking rows of at most the candidate depth of admitted outside pages that could rank within the lead limit, one graph query per source field, the ranking rows of the allowed citing pages, one segment text, and the recording page for its projection. To choose among citing pages, it scores each citing page's rows, which bisection finds in the path-sorted matrix (`embedding_index.PageScorer`); it never walks the whole matrix. The passage is cut once from that projection. A paired latency run of `recall_context`, before and after, measures the step on a reference where it fires, including a recording with a 512 KB transcript.

## Risks

- **A note's recording fires for many on-topic questions.** The floor compares the recording with the corpus, and a recording on its note's topic clears it often, far more often than alpha. One placement per call bounds the cost, and the goldens report the fire rate.

- **A placed recording pushes out a hit.** One placement per call bounds this, and the last returned hit gives way. The goldens comparison shows every change.
- **A weak vector match lands next to its note.** The chance floor (D2) keeps out a line that a random row would reach. The passage lets the agent judge it, and the explanation shows its similarity on the placed hit's ordering path.
- **The trim removes context that an agent used.** The trim removes at most one partial line on each side. `read_memory` at the offset still opens the full text.
- **A note links its recording by bare file name.** The step does not match such a link. The note keeps its rank, and the recording behaves as today.
- **A weak match in recall displaces a lead.** The chance floor for the lead's own recordings (D8a), or the threshold and the lead-limit rank (D8), the citation and the compiled role bound it, and a call serves one passage. The diagnostics name the displaced lead, and `lane_truncated` reports it. The recall goldens count how often the step fires and what it displaces.
- **Many pages outside the catalogue clear the threshold.** The step reads ranking rows only for admitted pages that could rank within the lead limit, so its reads stay bounded.
- **The graph lags a page's new link in a source field.** The outcome is `not_cited` until the graph catches up, as for every graph reader.
- **A machine transcript mishears a word.** The passage names the transcript engine, the speaker check and the language as the page records them, and says the lines come from a machine transcript.
- **The passage takes room from later leads.** Its matched line is cut to the size of its carrier, so it can push out about one lead. The rest of the passage takes only the room that leads, methods and first links leave. The diagnostics name every lead that the room did not hold.
