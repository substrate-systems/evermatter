## 1. Accept the save and verify its login before the replay

- [x] 1.1 Accept a save whose admission login check cannot finish, with a receipt that names only that save. Keep the refusal of a login that the issuer reports as ended, and of a resend, lookup or list that the service cannot verify.
      Verify: `test_a_save_whose_login_check_cannot_finish_is_queued_and_applied_once_its_login_verifies` and `test_admission_refuses_an_ended_login_and_rechecks_a_verified_receipt_at_release` pass.
- [x] 1.2 Prove that the replay of such a save never applies it when its login has ended, and that the owner's list and notice name the failure.
      Verify: `test_a_save_admitted_unverified_is_never_applied_when_its_login_has_ended` passes.
- [x] 1.3 Add a user note.
      Verify: the `User note decision` check passes.

## 2. Verify the released package

- [ ] 2.1 With the released wheel and disposable state, make the issuer unreachable for one save. Check that the save is accepted, then applied once the issuer answers.
