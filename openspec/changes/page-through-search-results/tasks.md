# Tasks

## 1. Ranked next page

- [x] 1.1 Mark a full first page of an owner's ranked search with `more_may_match` and mint a `continuation` that carries the page-one hit digests (`ranked_paging`).
- [x] 1.2 Serve a continued page from the fixed-depth ranking without the page-one hits, mark `list_changed` when that ranking moved, and end at the deepest pool.
- [x] 1.3 Lead with an outcome ("Found 15 matches; more may match.") and put the next page's call, or the advice to narrow, in `next_action`.
- [x] 1.4 Bound the decoder: the decoded size, checked before decoding, and a nested payload's `RecursionError`.
- [x] 1.5 Keep "Found N matches." for a page that holds every match, and the current reply for restricted callers, the governed path, the legacy `find` tool and passage results.
- [x] 1.6 Test no repeat and no gap across pages, the honest first line and its move, the plain count, the end of the pool, a changed ranking, a foreign, edited or hostile value and the scrubber.

## 2. Delivery

- [x] 2.1 Add the user note.
- [x] 2.2 Prove that a hybrid or vector unit filter search, which `list-every-unit-filter-match` gives no total, takes this ranked next page.
- [ ] 2.3 Blind review, CI, and merge after the `search_memory` reply freeze ends.
- [x] 2.4 Add the Python side of the parity: a read conformance case for each changed `search_memory` reply shape that a fixture reaches, and frozen token values. The shapes that design D7 marks open have no case yet; 2.7 carries them. Evidence: design D7, "Reply shapes and their cases", names the case of each reached shape on the `signals` fixture in `benchmarks/read_conformance/public_cases.jsonl`, among them `search-ranked-last-page`, `search-ranked-changed`, `search-ranked-pool-end` and `search-ranked-first-page-at-pool-depth` (`narrow_search`) and `search-unit-list-changed-last-page` (`list_changed`), which resolve `more` at run time; `tests/test_search_token_vectors.py` and design D7; `tests/test_read_conformance.py::test_a_search_case_continues_the_page_that_the_search_returns_at_run_time`.
- [ ] 2.6 Port the reply keys, first lines and `next_action` states to the Rust search, against the cases and values of 2.4.
- [ ] 2.7 Add a case for each reply shape that design D7 marks open, once a fixture, a principal other than the owner or a forced clock can reach it.
- [ ] 2.5 Check paging against the upgraded personal service, then sync and archive this change.
