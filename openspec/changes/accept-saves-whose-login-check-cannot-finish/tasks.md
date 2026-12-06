## 1. Accept the save and verify its login before the replay

- [x] 1.1 Accept a new save whose admission login check cannot finish, with a receipt that names only that save, and release that receipt with the bounded admission check. Keep the refusal of a login that the issuer reports as ended, and of a resend, lookup or list that the service cannot verify.
      Verify: `test_a_save_whose_login_check_cannot_finish_is_queued_and_applied_once_its_login_verifies`, `test_admission_refuses_an_ended_login_and_rechecks_a_verified_receipt_at_release` and `test_mcp_reply_carries_the_receipt_of_a_save_whose_login_check_cannot_finish` pass.
- [x] 1.2 Prove that the replay of such a save never applies it when its login has ended, and that the owner's list and notice name the failure.
      Verify: `test_a_save_admitted_unverified_is_never_applied_when_its_login_has_ended` passes.
- [x] 1.3 Bound one login's open saves that are stored before its login is verified, and keep the retryable refusal of a fetched Source save from such a login.
      Verify: `test_one_login_holds_a_bounded_number_of_unverified_saves`, `test_a_login_the_issuer_answers_for_leaves_the_unverified_bound` and `test_a_fetched_source_is_refused_while_its_login_check_cannot_finish` pass.
- [x] 1.4 Add a user note.
      Verify: the `User note decision` check passes.

## 2. Verify the released package

- [ ] 2.1 With the released wheel and disposable state, make the issuer unreachable for one save. Check that the save is accepted, then applied once the issuer answers.
