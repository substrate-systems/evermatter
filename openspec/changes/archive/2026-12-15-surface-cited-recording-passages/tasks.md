# Tasks

## 1. Passage

- [x] 1.1 Give `find_parts.passage_in` an explicit `whole_lines` argument, off by default. With it, trim the passage to whole timed lines when the timed-line parser reads the matched line. Keep today's cut when the matched line alone passes `MAX_PASSAGE_CHARS`. Turn it on only in `matched_passage`.
- [x] 1.2 On an audio or video hit, take `transcript_match_at` from the matched line of the trimmed passage.

## 2. Cited recording step

- [x] 2.1 (Superseded by 7.1.) At hit selection, add vector-lane pages within the rank gate (rank at most `limit`) through `extra_paths`. Keep only audio or video pages that a selected compiled page lists by path in a source field. Check the request deadline before the first page read.
- [x] 2.2 In `finish()`, after the transcript lift, read the first three compiled hits among the returned positions before the last. Place the first qualifying recording that ranks below its note directly after it. Place at most one.
- [x] 2.3 Record `inserted`, `already_shown`, `cited_not_retrieved`, `none_listed` or `skipped_deadline` in the retrieval explanation's final ordering. Name the step on a placed hit's ordering path.

## 3. Proof

- [x] 3.1 Test through the search operation on a temporary vault with English distractor pages, so a page that only the vector lane ranks does not reach the top on its own. A note lists a timed recording in another language, and a query paraphrases a moment that the note omits. Expect the recording directly after the note, a passage that opens on a timed line, and `transcript_match_at` on the matched line. Show that the test fails on `main` first.
- [x] 3.2 (The rank-gate refusal is superseded by 7.3.) Test the refusals: a recording outside the rank gate, a recording that the caller may not read, and an explicit `prefer_compiled`. Expect no placement and the outcome that the spec names.
- [x] 3.3 Test that `passage_in` without `whole_lines` returns what it returned before, so projected passages do not change.
- [x] 3.4 Test the outcomes `none_listed` and `skipped_deadline`.
- [ ] 3.5 Run the real-model incident replay case `rainwater-recollection-reports-the-recordings-passage-with-time-and-label` over repeats on `main` and on this change, after section 4. Compare the pass rate and how directly the answer quotes the moment. Assert `cited_recording.outcome` from each run's recall reply. Expect the agent to paraphrase the moment from the passage. Outcome on 15 December 2026: the search half passed; the recall half was not exercised. Task 7.4 covers recall on a real vault.
- [x] 3.6 Compare the retrieval goldens before and after, and report how often the step fires. Run a paired latency measurement, before and after, on a reference where the step fires. Evidence: a run file, noted in the PR.

## 4. Cited recording in recall

- [x] 4.1 Add `chance_band.semantic_threshold`, which returns the level that `semantic_band` applies, or `None` when it cannot calibrate. Make `semantic_band` use it.
- [x] 4.2 In `_resident_vector_paths`, keep the threshold and the unmasked scores. List the outside pages whose best non-stale row clears the threshold, with that row.
- [x] 4.3 Beside `epistemic_graph.named_in_field`, add a reverse lookup. It returns the pages that name each given page in one front-matter field, in one query. It returns `None` while the graph cannot say.
- [x] 4.4 In `task_candidates`, after the lead cut, run the step whenever the dense reading produced scores. Run it under `request_budget.leaving` and `lexstore.stopping_at_budget`.
- [x] 4.5 Apply the lead admission legs, except catalogue eligibility, to the outside pages. Read stored ranking rows only for pages within the lead-limit rank, and keep the recordings.
- [x] 4.6 Find the allowed compiled pages that cite a qualifying recording and that the turn slice does not serve. Choose the carrier: a citing lead, a selected method, or the best citing page in the last place.
- [x] 4.7 In `compile_context`, project the recording light and read the best row's segment text through the matrix's chunk proof. Cut the whole-line window once from the projected body, without withheld spans.
- [x] 4.8 Seat the carrier and the matched line, cut to the carrier's size, after the selected methods. Grow the passage into the room left before other links. Name every evicted lead.
- [x] 4.9 Pass the recording's `extracted_by`, `speaker_verification` and `asr_language` through, and say that the lines come from a machine transcript.
- [x] 4.10 Make `pin` and the final guard recheck the recording with its carrier. Record the recording in the reply's reach and in the served context.
- [x] 4.11 Keep `recording_passage` among the compact reply's lead keys in `recall_summary.ITEM_KEEP`.

## 5. Recall proof

- [x] 5.1 Test through `recall_context` on a temporary vault with more catalogue pages than the lexical depth. A compiled page cites a timed recording in another language, and it fuses past the lead limit.
- [x] 5.2 In that test, expect `brought_in`, the displaced lead named, and a passage that opens on the matched line with its transcript fields. Show that the test fails on `main` first.
- [x] 5.3 Test the refusals: a recording past the lead-limit rank, one that the caller may not read, one that no compiled page cites, and a restricted caller. Expect the outcomes that the spec names.
- [x] 5.4 Test a citing page that only the turn slice serves, and a selected method of a citing page. Expect `left_out`, and a passage on the method item.
- [x] 5.5 Test a reply too small for the matched line, and a recording that changes before the final guard. Expect `left_out` with `budget`, and a withheld block.
- [x] 5.6 Run the recall goldens before and after. Report how often the step fires and which leads it displaces. Evidence: a run file, noted in the PR.
- [x] 5.7 Run a paired latency measurement of `recall_context`, before and after, on a reference where the step fires. Include a recording with a 512 KB transcript. Evidence: a run file, noted in the PR.

## 7. Gate correction (13 December 2026)

- [x] 7.1 Replace search's rank gate with the chance floor of D2: score each note's listed audio and video pages by bisection under the lane's page cut, and calibrate chance on the lane's own scan (`chance_band.chance_floor`).
- [x] 7.2 Add recall's lead pass (D8a): score the leads' listed pages through the resident matrix, and attach the first qualifying recording to its lead.
- [x] 7.3 Test both surfaces on a recording that many pages outrank, and on a listed recording that matches only by chance. Show that the outranked case fails on `main`.
- [x] 7.4 After the release installs, run questions that recall a recorded moment, and unrelated questions, on a real vault through search and recall. Pass: each recollection returns a passage from a cited recording after its note (search) and on its lead (recall); each unrelated question returns none.
- [x] 7.5 Include the lead pass and a reranked search whose selected compiled pages all list recordings in the paired latency run of 5.7.

## 6. Delivery

- [x] 6.1 Extend the user note to recall.
- [x] 6.2 Get an independent review, then merge and release.
- [x] 6.3 After the release, archive this change with `openspec archive`, which synchronises the specs.
