## 1. Derive the hash from the token

- [x] 1.1 Commit a reviewed-none edit that carries its `transition_token` without `relation_review_hash`, binding the server's own transition hash (commit 01ad6bd0f3). Proof: `test_a_validated_transition_commits_with_its_decision_and_no_hash` in `tests/test_semantic_lifecycle_writers.py`.
- [x] 1.2 Keep refusing a hash that is sent and differs (commit 01ad6bd0f3). Proof: `test_commit_still_rejects_the_wrong_relation_review_hash` in `tests/test_existing_edit_review_handshake.py`.
- [x] 1.3 Save a line on a profile page that links nowhere through `add_observation` with `review` and `unlinked_reason` (commit 01ad6bd0f3). Proof: `test_a_connected_agent_saves_a_line_on_a_profile_page_that_links_nowhere` in `tests/test_profile_write_guard.py`.
- [x] 1.4 Save an edit through `edit_note` the same way (commit 1248982b51). Proof: `test_a_connected_agent_saves_an_edit_on_a_profile_page_that_links_nowhere` in `tests/test_profile_write_guard.py`.

## 2. Refusals name a call the tool can make

- [x] 2.1 Spell `transition_token` as `review` for `add_observation`, so a refusal for a missing relation decision carries a retry (commit 1248982b51). Proof: `test_a_review_sent_without_the_reason_is_refused_with_a_retry_that_saves` in `tests/test_profile_write_guard.py`.
- [x] 2.2 Spell it for `edit_note` too (commit edc51653a8). Proof: `test_a_review_sent_to_edit_note_for_an_observation_without_the_reason_is_refused_with_a_retry_that_saves` in `tests/test_profile_write_guard.py`.

## 3. Proof and closure

- [x] 3.1 Run the touched test modules and the OpenSpec strict gate before and after the archive.
- [x] 3.2 Archive this change with `openspec archive`.
