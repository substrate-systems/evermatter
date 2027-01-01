## 1. A held upload belongs to the login

- [x] 1.1 Record the login on the ticket, the status, the hold, the upload session and the note of a kept file, and carry it from the ticket when the file arrives without an access token.
      Verify: `test_a_file_held_by_a_busy_save_is_saved_after_the_login_renewed`, `test_a_file_that_arrives_after_a_renewal_belongs_to_the_login` and `test_an_upload_in_parts_stays_with_its_login_across_renewals` pass.
- [x] 1.2 Accept the access session or the login in every reader, through one helper, and give everybody else the earlier answers.
      Verify: `tests/test_upload_login_renewal.py` passes.
- [x] 1.3 Count held files, tickets and upload sessions by login.
      Verify: `test_a_renewal_gives_a_login_no_second_hold_quota` and `test_a_renewal_gives_a_login_no_second_ticket_or_session_quota` pass.

- [x] 1.4 Give the link of an upload the same owner as its ticket and its status.
      Verify: `test_a_link_is_ended_by_the_login_that_opened_it` and `test_a_link_outlives_the_access_token_only_when_it_names_the_login` pass.
- [x] 1.5 Say "login" in the texts that an agent reads about held files and their room.
      Verify: no text of `held_uploads.py`, `import_upload.py`, `commands.py` or `operation_entries.py` gives a held file to a session.

## 2. A ticket outlives its access token

- [x] 2.1 Recheck a ticket by its login when its file arrives, and leave every other delegation as it is.
      Verify: `test_a_file_sent_after_the_access_token_ended_is_kept`, `test_a_ticket_of_an_ended_login_takes_no_file`, `test_a_login_that_ends_while_the_file_arrives_keeps_nothing`, `test_a_short_task_s_ticket_ends_with_its_session` and `test_an_ended_access_token_still_ends_every_other_delegation` pass.
- [x] 2.2 End a ticket that names no login with its access session.
      Verify: `test_a_ticket_that_names_no_login_ends_with_its_access_token` passes.
- [x] 2.3 Answer 503 while the session store cannot be read, and keep the ticket.
      Verify: `test_a_session_store_that_fails_once_costs_a_ticket_nothing` passes.
- [x] 2.4 Replace a login's older upload in parts of the same file on a personal server.
      Verify: `test_a_login_s_new_upload_replaces_its_abandoned_one_of_the_same_file` passes.

## 3. After the release

- [ ] 3.1 See on a personal server that an app saves a held file after it renewed its access token, and write down the date here.
