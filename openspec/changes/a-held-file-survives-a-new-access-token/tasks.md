## 1. A held upload belongs to the login

- [x] 1.1 Record the login on the ticket, the status, the hold, the upload session and the note of a kept file, and carry it from the ticket when the file arrives without an access token.
      Verify: `test_a_file_held_by_a_busy_save_is_saved_after_the_login_renewed`, `test_a_file_that_arrives_after_a_renewal_belongs_to_the_login` and `test_an_upload_in_parts_stays_with_its_login_across_renewals` pass.
- [x] 1.2 Accept the access session or the login in every reader, through one helper, and give everybody else the earlier answers.
      Verify: `tests/test_upload_login_renewal.py` passes.
- [x] 1.3 Count held files, tickets and upload sessions by login.
      Verify: `test_a_renewal_gives_a_login_no_second_hold_quota` and `test_a_renewal_gives_a_login_no_second_ticket_or_session_quota` pass.

## 2. A ticket outlives its access token

- [x] 2.1 Recheck a ticket by its login when its file arrives, and leave every other delegation as it is.
      Verify: `test_a_file_sent_after_the_access_token_ended_is_kept`, `test_a_ticket_of_an_ended_login_takes_no_file`, `test_a_short_task_s_ticket_ends_with_its_session` and `test_an_ended_access_token_still_ends_every_other_delegation` pass.

## 3. After the release

- [ ] 3.1 See on a personal server that an app saves a held file after it renewed its access token, and write down the date here.
