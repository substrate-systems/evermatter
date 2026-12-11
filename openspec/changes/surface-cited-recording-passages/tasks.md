# Tasks

## 1. Passage

- [x] 1.1 Give `find_parts.passage_in` an explicit `whole_lines` argument, off by default. With it, trim the passage to whole timed lines when the timed-line parser reads the matched line. Keep today's cut when the matched line alone passes `MAX_PASSAGE_CHARS`. Turn it on only in `matched_passage`.
- [x] 1.2 On an audio or video hit, take `transcript_match_at` from the matched line of the trimmed passage.

## 2. Cited recording step

- [x] 2.1 At hit selection, add vector-lane pages within the rank gate (rank at most `limit`) through `extra_paths`. Keep only audio or video pages that a selected compiled page lists in `sources` by path. Check the request deadline before the first page read.
- [x] 2.2 In `finish()`, after the transcript lift, read the first three compiled hits among the returned positions before the last. Place the first qualifying recording that ranks below its note directly after it. Place at most one.
- [x] 2.3 Record `inserted`, `already_shown`, `cited_not_retrieved`, `none_listed` or `skipped_deadline` in the retrieval explanation's final ordering. Name the step on a placed hit's ordering path.

## 3. Proof

- [x] 3.1 Test through the search operation on a temporary vault with English distractor pages, so a page that only the vector lane ranks does not reach the top on its own. A note lists a timed recording in another language, and a query paraphrases a moment that the note omits. Expect the recording directly after the note, a passage that opens on a timed line, and `transcript_match_at` on the matched line. Show that the test fails on `main` first.
- [x] 3.2 Test the refusals: a recording outside the rank gate, a recording that the caller may not read, and an explicit `prefer_compiled`. Expect no placement and the outcome that the spec names.
- [x] 3.3 Test that `passage_in` without `whole_lines` returns what it returned before, so projected passages do not change.
- [x] 3.4 Test the outcomes `none_listed` and `skipped_deadline`.
- [ ] 3.5 Run the real-model incident replay case `rainwater-recollection-reports-the-recordings-passage-with-time-and-label` on `main` and on this change, after section 4. Expect it to fail on `main` and pass on this change.
- [ ] 3.6 Compare the retrieval goldens before and after, and report how often the step fires. Run a paired latency measurement, before and after, on a reference where the step fires. Evidence: a run file, noted in the PR.

## 4. Cited recording in recall

- [ ] 4.1 In `_resident_vector_paths`, keep the unmasked row scores and the stale set for the request, beside the turn vector. In the same pass, rank the pages outside the allowed set by their best row.
- [ ] 4.2 Beside `epistemic_graph.named_in_field`, add a reverse lookup. It returns the pages that name each given page in one front-matter field, in one query. It returns `None` while the graph cannot say.
- [ ] 4.3 In `task_candidates`, after the lead cut, check the request deadline. Then take the first `depth` outside pages and read their media and page types from the stored ranking rows.
- [ ] 4.4 Admit recordings through the lead admission legs, except catalogue eligibility. Compute the band over admitted rows plus recording rows. Read the cleared best segments in one read, and keep the timed ones.
- [ ] 4.5 Find allowed compiled notes that cite a qualifying recording. Attach the passage to the highest-ranked citing lead, or bring in the best-scoring citing note in the last place. Record `cited_recording`, the displaced lead and `lane_truncated`.
- [ ] 4.6 In `compile_context`, project the recording light and read the best row's chunk text. Cut the whole-line window from the matched line, without withheld spans.
- [ ] 4.7 Seat the carrying lead and the matched line after the selected methods. Grow the passage by whole lines into the room left before other links. Otherwise report `left_out` and `budget`.
- [ ] 4.8 Make `pin` and the final guard recheck the recording with its lead. Add the recording to the reply's reach.
- [ ] 4.9 Keep `recording_passage` among the compact reply's lead keys in `recall_summary.ITEM_KEEP`. Land it after the agenda change that owns that file, or within it by agreement.

## 5. Recall proof

- [ ] 5.1 Test through `recall_context` on a temporary vault with English distractor notes. A compiled note lists a timed recording in another language and fuses past the lead limit.
- [ ] 5.2 In that test, a turn paraphrases a moment that the note omits. Expect `brought_in`, the displaced lead named, and a passage that opens on the matched line. Show that the test fails on `main` first.
- [ ] 5.3 Test the refusals: a recording that the caller may not read, a recording that no compiled note cites by path, and a restricted caller. Expect no passage and the outcome that the spec names.
- [ ] 5.4 Test a reply too small for the matched line, and a recording that changes before the final guard. Expect `left_out` with `budget`, and a withheld block.
- [ ] 5.5 Run a paired latency measurement of `recall_context`, before and after, on a reference where the step fires. Evidence: a run file, noted in the PR.

## 6. Delivery

- [ ] 6.1 Extend the user note to recall.
- [ ] 6.2 Get an independent review, then merge and release.
- [ ] 6.3 After the release, archive this change with `openspec archive`, which synchronises the specs.
