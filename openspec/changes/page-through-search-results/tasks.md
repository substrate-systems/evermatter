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
- [x] 2.4 Add the Python side of the parity: a read conformance case for each `search_memory` reply shape that design D7, "Reply shapes and their cases", lists with a case, and frozen token values. It claims those shapes only; the rest are 2.7. Evidence: the cases that D7 names on the `signals` fixture in `benchmarks/read_conformance/public_cases.jsonl`, which resolve `more` at run time or carry a literal value; `tests/test_search_token_vectors.py` and design D7; `tests/test_read_conformance.py::test_a_search_case_continues_the_page_that_the_search_returns_at_run_time`.
- [ ] 2.6 Port the reply keys, first lines and `next_action` states to the Rust search, against the cases and values of 2.4 and 2.7, and hand back to Python every request of a shape that design D7 marks "Rust refuses; Python answers".
- [x] 2.7 Add a case for each reply shape that 2.4 left without one, where a fixture or a literal value reaches it, and mark each other shape "Rust refuses; Python answers" in design D7 with its reason. Evidence: design D7 names a case for Ranked page one, cut, ending otherwise; Ranked page, continued and empty, ending otherwise; List page, continued and empty; Widen note, no complete list; Widen note, ties left out; Category list, beyond the pool; `next_action` on a cut page with a picture; Refusal, more or deep under a read view; Widen note, connection without ties; Category list, other callers. The `many-categories` fixture in `benchmarks/read_conformance/fixtures.py` holds more categories and ties than a search covers, a picture that a note embeds and a scope that serves the owner's read view, and a case's `meta` selects that view (`tests/test_read_conformance.py::test_a_case_sends_its_request_metadata_to_python_and_its_read_view_to_the_engine`). D7 marks the other seven and says why: the person check (tried: faces stay off through public tools), some near categories counted, near categories skipped or unavailable, the category list cut by the clock or without counts, a warming index, and a caller with no list that sends `more` (tried: a read view refuses `more` first).
- [ ] 2.5 Check paging against the upgraded personal service, then sync and archive this change.
