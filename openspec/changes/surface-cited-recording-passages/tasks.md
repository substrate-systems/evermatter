# Tasks

## 1. Passage

- [ ] 1.1 Give `find_parts.passage_in` an explicit `whole_lines` argument, off by default. With it, trim the passage to whole timed lines when the timed-line parser reads the matched line. Keep today's cut when the matched line alone passes `MAX_PASSAGE_CHARS`. Turn it on only in `matched_passage`.
- [ ] 1.2 On an audio or video hit, take `transcript_match_at` from the matched line of the trimmed passage.

## 2. Cited recording step

- [ ] 2.1 At hit selection, add vector-lane pages within the rank gate (rank at most `limit`) through `extra_paths`. Keep only audio or video pages that a selected compiled page lists in `sources` by path. Check the request deadline before the first page read.
- [ ] 2.2 In `finish()`, after the transcript lift, read the first three compiled hits among the returned positions before the last. Place the first qualifying recording that ranks below its note directly after it. Place at most one.
- [ ] 2.3 Record `inserted`, `already_shown`, `cited_not_retrieved`, `none_listed` or `skipped_deadline` in the retrieval explanation's final ordering. Name the step on a placed hit's ordering path.

## 3. Proof

- [ ] 3.1 Test through the search operation on a temporary vault with English distractor pages, so a page that only the vector lane ranks does not reach the top on its own. A note lists a timed recording in another language, and a query paraphrases a moment that the note omits. Expect the recording directly after the note, a passage that opens on a timed line, and `transcript_match_at` on the matched line. Show that the test fails on `main` first.
- [ ] 3.2 Test the refusals: a recording outside the rank gate, a recording that the caller may not read, and an explicit `prefer_compiled`. Expect no placement and the outcome that the spec names.
- [ ] 3.3 Test that `passage_in` without `whole_lines` returns what it returned before, so projected passages do not change.
- [ ] 3.4 Test the outcomes `none_listed` and `skipped_deadline`.
- [ ] 3.5 Run the real-model incident replay case `rainwater-recollection-reports-the-recordings-passage-with-time-and-label` on `main` and on this change. Expect it to fail on `main` and pass on this change.
- [ ] 3.6 Compare the retrieval goldens before and after, and report how often the step fires. Run a paired latency measurement, before and after, on a reference where the step fires. Evidence: a run file, noted in the PR.

## 4. Delivery

- [ ] 4.1 Add a user note.
- [ ] 4.2 Get an independent review, then merge and release.
- [ ] 4.3 After the release, archive this change with `openspec archive`, which synchronises the specs.
