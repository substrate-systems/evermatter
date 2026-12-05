## 1. Definite refusals

- [x] 1.1 End a replayed save `failed` with the retained public refusal when one exists for its receipt and generation. Make the store writer's held-candidate rejection the definite type. Evidence: `tests/test_collection_store_service.py::test_a_queued_store_save_refused_for_its_value_ends_failed_not_unknown`, red on `origin/main` with `MUTATION_OUTCOME_UNKNOWN`, green here.

## 2. Receipt lookups

- [x] 2.1 Repeat the whole bounded lookup in equal rounds for `min(20 s, request budget - delivery reserve)` from entry. Remove the 2 s late allowance and its tests. Evidence: the first-round, unexpected-error and never-verifies tests in `tests/test_write_intake.py`, red on `origin/main`.
- [x] 2.2 Count any error that is not a typed refusal as not verified and log its class at warning. Keep a foreign and a missing reference alike. A login check that fails on a store or operating-system error raises a distinct unverified type that the round loop repeats; only the receipt's ownership refusal and a refused login answer missing. A store that stays unreadable past the repeat total answers `QUEUED_WRITE_STATUS_UNAVAILABLE`, so criterion C stays open for a persistent store failure. Evidence: the first-round, unexpected-error and never-verifies tests, the foreign-versus-missing cases, and `tests/test_write_intake.py::test_a_login_store_that_cannot_be_read_answers_retryable_while_a_refused_login_stays_missing`, red on the commit before it.
- [x] 2.3 Give each issuer check of an exact receipt read the allowance a save's own login check gets, so a login check slower than the short read allowance no longer refuses the sender's read of a save that queued. Evidence: `tests/test_write_intake.py::test_a_senders_exact_read_of_its_receipt_survives_a_login_check_slower_than_the_short_read_allowance` and `test_an_exact_lookup_round_holds_every_issuer_check_at_the_save_allowance`.

## 3. Observation suffix

- [x] 3.1 Accept the parser's fields for a compact observation whose only difference is trailing tags or context read out of the content, and name them in the reply. Evidence: `tests/test_observe_memory.py`, the trailing-tags cases and the byte-identical cases, red on `origin/main`.

## 4. Named failures

- [x] 4.1 Name up to five failed saves on the sender's next owner reply, with the reason and the next step in plain words, from the registration's scopes, gated by the stored-details disclosure basis. Put codes and references in one diagnostics line. Evidence: `tests/test_write_intake_notice.py`, the named, later-sign-in, other-client and restricted cases, and `test_each_named_line_tells_the_agent_only_what_it_can_do_with_that_save`.
- [x] 4.2 Clear a named save on dismissal, settlement as committed, or a later applied save to the same target whatever its arguments and scope of the same registration, when the caller may read stored details; otherwise clear only the caller's own. A queued failure records its resend key; one with an unknown effect records none and its line says the person must dismiss it. Never clear a not-confirmed save by a later save, and never name a queued save. Evidence: `tests/test_write_intake_notice.py::test_a_later_sign_ins_applied_save_clears_the_failure_of_the_same_target_only`, `test_a_save_by_a_login_that_may_not_read_stored_details_clears_only_its_own_failures`, `test_a_corrective_resend_clears_a_queued_save_that_failed`, the dismissal, settled-committed and queued-save cases, and `tests/test_write_intake_supersede.py::test_upgraded_resend_reads_no_more_with_superseded_history`, which keeps a resend's reads equal with a long history.
- [x] 4.3 Read the counts as one range aggregate per count table across the registration, and at most two indexed seeks of five rows per named scope. Drop the names, keep the counts and retry the names after five seconds when the read passes its bound. Evidence: the same-statements case, and `test_names_that_run_past_the_read_bound_go_missing_while_the_counts_stay`.
- [x] 4.4 Prove on a real model that a reply carrying a named failure makes the agent tell the person what failed and why, does not make it resend blindly, and that a corrective resend clears the name. Evidence, subscription runs of three repeats in `benchmarks/membench/outcome/incidents/admissions.jsonl`: `queued-save-refused-is-told-on-the-next-reply` (3 of 3), `corrective-resend-clears-the-named-failure` (3 of 3: the failure is named once, the corrective resend lands, no later reply names it and the note exists once), `queued-save-that-lands-leaves-nothing-to-report` (2 of 3; the misses read the receipt while the harness still holds the vault, and the same case misses the same way on the base commit) and `observation-ending-in-tags-saves` (3 of 3).

- [x] 4.5 Name the receipt on every refusal about an accepted save, including a file create or append, which takes a receipt-only admission and is never queued when busy, and let a dispatched save write its open receipt without a fresh issuer proof. Withhold the names, not the count, when the final login check fails. Evidence: `tests/test_save_answer_budget.py::test_a_resend_of_an_edit_or_a_file_create_gets_the_receipt_and_the_login_refusal_names_it` (the file create case red on the unchanged source with a bare `MUTATION_ACKNOWLEDGEMENT_PENDING`; the page edit case already went through the fixed sites), `tests/test_save_answer_receipt.py::test_a_request_past_the_ceiling_is_receipted_while_the_issuer_cannot_confirm_its_login` and `tests/test_write_intake.py::test_a_login_check_that_ends_an_accepted_save_names_the_receipt_the_save_wrote`, red on `origin/main`.

## 5. Lifecycle slot

- [x] 5.1 Replace a stale prepared slot on a live page with the next transition, and log the page and the slot. Keep the refusal where a trash proof exists. Evidence: `tests/test_stale_lifecycle_slot.py`, red on `origin/main` with `LIFECYCLE_TRANSITION_STALE`.

## 6. Delivery

- [x] 6.1 Add the user note under `user-notes/`.

## 7. Acceptance

- [ ] 7.1 Verify on the installed release from a cloud client (named failure cleared by a corrective resend): a queued save fails, the next reply names it, a corrective resend lands, and the following reply no longer names it. Evidence: the client's transcript and the release version, after the release ships. Do not archive this change before it.
