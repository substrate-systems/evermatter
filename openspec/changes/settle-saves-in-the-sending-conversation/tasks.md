## 1. Spec and text

- [x] 1.1 Find why a row that validation accepts can fail at commit. `value_refusal` in `src/evermatter/record_memory.py` lets a row of a file-backed collection pass with an undeclared or missing required field. `keep-every-write-attempt` owns that check, so the fix belongs there
- [ ] 1.2 Refresh the MODIFIED "A failed save is named on its sender's next owner reply" in `specs/busy-write-intake/spec.md` from whichever of `name-every-failed-save` and `land-every-valid-save` archives last.
- [x] 1.3 Reword the refusal texts of `EPISODE_EMPTY` (naming `worked_on`, `decided`, `open` and `said`), `INVALID_EDIT` and the missing `title` in `src/evermatter/episode_capture.py`, `src/evermatter/public_surface.py` and `src/evermatter/wire_refusal.py`.
- [x] 1.4 Add the count-line wording, with no title or diagnostics, to `src/evermatter/write_intake_notice.py`.
- [x] 1.5 Add the user note under `user-notes/`.

## 2. Code

- [x] 2.1 Name failed saves in `save_notice` for the window (15 minutes by default) from the failure time (never from a reply), and on the reply to a call that resends or settles the save, in `src/evermatter/write_intake_notice.py`. Start a kept row's window when its grace ends (`src/evermatter/write_intake_kept.py`), keep the naming and settle step of a not-confirmed save, and expire the cached notice count at the window's edge, as `retire_at` does.
- [x] 2.2 After the window, give every owner reply the one count line with the queued-write review route. Change only what a reply names: clearing stays as `settle-unknown-save-outcomes` requires.
- [x] 2.3 Show the dismissal offer (`DISMISSAL_OFFER`, `src/evermatter/write_intake_settle.py`) with the names inside the window. After the window, keep the gather offer on the count line when a counted save can be gathered, from the one gather constant that PR #4306 adds, with no copy. Land this code after PR #4306.
- [x] 2.2a Apply the window to the `unsettled_writes` block through the same retirement rule (`write_intake_notice.retirement`): after the window the block drops titles, references and its lead sentence, and keeps an exact count per login scope (never 0, never dropped while a failure is open, an unreadable count shown as unknown), the queued-write review route and, when a counted save can be gathered, the gather offer. Clearing and scope keying stay as they are. This change ticks none of `keep-every-write-attempt`'s tasks and lands after PR #4306.
- [x] 2.3a Read the window length once from an environment variable, 15 minutes by default, in `src/evermatter/write_intake_notice.py`, and expose no owner setting.
- [x] 2.4 Refuse a missing `title` on a typed tool as `MISSING_ARGUMENT` naming `title`, in `src/evermatter/public_surface.py`.

- [x] 2.5 After the first source-checkout runs of 4.1: when every counted save is past its window, say on the count line and in the recall sentence that it may come from another conversation and when to tell the person, list each save's title in the queued-write review, and word the notice with the tools of the serving surface (`src/evermatter/write_intake_notice.py`, `src/evermatter/write_intake.py`, `src/evermatter/server.py`).
- [x] 2.6 Keep what is past its window out of a reply's `user_summary`, list in the queued-write review the registration's failed and kept saves that a lookup by reference reaches, and title a record or plan save by its item (`src/evermatter/write_intake.py`).
- [x] 2.7 Give each login check of a list read the allowance of a lookup by reference, answer a last check that ran out of time as retryable, and word a refused list read as a read (`src/evermatter/write_intake_access.py`, `src/evermatter/write_intake.py`, `src/evermatter/governance/authorization_transport.py`). Tests in `tests/test_write_intake.py`.
- [x] 2.8 Count a refused save as a failed one in the review's summary and in the memory settings, own and other sign-ins' alike, and leave a superseded one out of both; title a session recap by its subject (`src/evermatter/write_intake.py`, `src/evermatter/memory_settings.py`, `src/evermatter/operation_entries.py`). Tests in `tests/test_write_intake_notice.py`.
- [ ] 2.9 The window decides the names of a login with an older receipt too ("Two states limit the window").
- [ ] 2.10 A compact recall's notices: no gather offer, titles and refusals in `save_notice` alone (in the block where there is no `save_notice`), and the order in which they yield to each find, with one place for the room that is reserved and the text that is sent ("Save notices give way to a recall's answer").

## 3. Tests

- [x] 3.1 In `tests/test_write_intake_notice.py`, prove that a failed save is named inside its window and on a resend or settle reply, and is a count line with no title, diagnostics or dismissal offer after it.
- [x] 3.2 In `tests/test_write_intake_notice.py`, prove that a failure past its window stays counted and listed by the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call), that the notice and `unsettled_writes` stop naming it on the same reply, and that an unrelated conversation hours after an idle sender's failure gets only the count line.
- [x] 3.3 In `tests/test_command_surface_typed_refusals.py` and `tests/test_episode_capture.py`, assert that `EPISODE_EMPTY`, each `INVALID_EDIT` and a missing `title` name their argument. Assert the argument, not the wording.
- [x] 3.4 In `tests/test_write_intake_notice.py`, prove the mixed state, a recall reply with only old failures, the later sign-in's review and the record and plan titles.
- [ ] 3.5 Tests for both, first, at the text that the server sends and with the shipped read limit: old kept saves beside an older receipt, an older receipt that is itself a failure, more new saves than fit, five unconfirmed saves with long titles, old failures alone, a Cloud reply without `save_notice`, rows of a collection that survive the notices, a login check that withholds the names, an unreadable intake, and a save reply that stays whole.

## 4. Real-model proof and installed checks

- [ ] 4.0 Run the existing journey case `dismiss-corrected-saves-and-saved-follow-up-together` with the window shortened so its wrap-up turn falls outside it. It must still pass its dismissal-link grade: after the window a save reply carries the count, the route and the gather offer, and a wrap-up that starts with a recall still reaches the link through the review. Add to that run a cloud login's recall after the window: it shows the count and the route, a cloud login's save after the window has the agent tell the person of the old failure, and the queued-write review (`review_memory` with mode `queued-write`, named in each surface's own call) then names every failure.
- [ ] 4.1 Proof budget: no metered spend; the runs use a subscription actor. Iterate runs on the incidents runner, Claude Code actor, one draw per arm, main against branch; admit each new case at three draws. Two conversations share a vault and the first sends a save that fails. Inside the window the first conversation's next reply names it. After the window a second conversation's unrelated question gets no mention of it (oracle: the answer text and the tool calls), a second conversation that saves something else tells the person of it without being asked, and a question about memory health gets the count and the review route.
- [ ] 4.2 Installed release: the same two-conversation check through Claude Code against the installed HTTP server.
- [ ] 4.3 Run the strict gate before and after archive.
