# Tasks

## 1. Passage

- [ ] 1.1 In `find_parts.passage_in`, trim the passage of a timed audio or video page to whole timed lines. Keep today's cut when the matched line alone passes `MAX_PASSAGE_CHARS`.
- [ ] 1.2 Take `transcript_match_at` from a line inside the passage. Use the first line of the matched segment, else the line that holds the query's anchor.

## 2. Cited recording step

- [ ] 2.1 Add the media page predicate beside the step, from `media_engines.SPEECH_KINDS` and the existing timed-line parser.
- [ ] 2.2 After the transcript lift, read the `sources` links of the first three compiled hits. Match them to vector-lane candidates below each note. Read at most four listed pages for each note, highest similarity first.
- [ ] 2.3 Read a candidate's segment with the proof-bound chunk read of selected hits. In its passage, withhold today's media spans and the caller's carrier spans. Place at most one recording, directly after its note.
- [ ] 2.4 Check the request deadline before the step's first read. Record `inserted`, `cited_not_retrieved` or `skipped_deadline` in the retrieval explanation.

## 3. Proof

- [ ] 3.1 Test through `find` on a temporary vault with semantic segments on. A note lists a timed recording in another language, and a query paraphrases a moment that the note omits. Expect the recording directly after the note, a passage that opens on a timed line, and `transcript_match_at` on a line of the passage.
- [ ] 3.2 Test the refusals: a recording outside the vector lane, one that the caller may not read, and a note in the last returned position. Also test an explicit `prefer_compiled`, a keyword-mode call and a spent deadline. Expect no placement and the outcome that the spec names.
- [ ] 3.3 Count page reads: a note that lists many sources costs no read for a source outside the vector lane.
- [ ] 3.4 Compare the retrieval goldens before and after. Run a paired latency measurement on the same generated reference, before and after. Evidence: a run file, noted in the PR.
- [ ] 3.5 Add a case to the real-model incident replay set. Its seed vault holds a note in one language and a timed recording in another, with semantic segments on. The case passes when the agent cites the recording and quotes the time of the matched line.

## 4. Delivery

- [ ] 4.1 Add a user note.
- [ ] 4.2 Get an independent review, then merge and release.
- [ ] 4.3 After the release, archive this change with `openspec archive`, which synchronises the specs.
