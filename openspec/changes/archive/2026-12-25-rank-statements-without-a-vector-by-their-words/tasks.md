# Tasks

The tests named here are in `tests/test_category_candidate_algebra.py`.

## 1. Ranking

- [x] 1.1 In hybrid and vector mode a statement without a vector takes the rank of its words, and the other statements keep the vector lane: `test_a_statement_without_a_vector_leaves_its_category_the_search_by_meaning`, `test_a_statement_without_a_vector_keeps_the_place_that_its_words_give_it`
- [x] 1.2 A common word lends its rank too: a new statement that shares only the topic of its category stays in the results, and so does the answer in other words: `test_a_new_statement_that_shares_only_the_topic_of_its_category_stays_in_the_results`, `test_a_new_statement_that_shares_only_a_common_word_leaves_the_answer_in_the_results`
- [x] 1.3 A vector from an older image of a page still ranks a statement whose authored state is the same: `test_a_statement_added_to_a_page_leaves_the_vectors_of_its_unchanged_statements`

## 2. Disclosure

- [x] 2.1 `partial_coverage` holds `statements_without_vector`, `search_memory` says its notice, and a cached result keeps both: `test_every_door_says_when_a_statement_could_be_matched_by_its_words_alone`
- [x] 2.2 The notice on the dimension filter comes only with the marker of the dimension scan: the same test
- [x] 2.3 An explained search names the borrowed rank and shows no vector rank for that statement: `test_an_explained_search_shows_the_rank_that_stands_in_for_a_missing_vector`
- [x] 2.4 An explained search reports merged places only when a word rank stands in: `test_an_explained_search_merges_no_places_when_no_word_matches`

## 3. Delivery

- [x] 3.1 Sync the deltas into the specs and archive this change in the same delivery
