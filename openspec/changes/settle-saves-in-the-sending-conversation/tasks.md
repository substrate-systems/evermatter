## 1. Spec and text

- [ ] 1.1 Confirm which `value_refusal` branch in `src/evermatter/record_memory.py` the 2026-12-20 `add_record` append took (undeclared fields, missing required fields), before any code change.
- [ ] 1.2 Refresh the MODIFIED "A failed save is named on its sender's next owner reply" in `specs/busy-write-intake/spec.md` from whichever of `name-every-failed-save` and `land-every-valid-save` archives last, and re-read "A Records value its declared fields refuse is refused before queueing" from `keep-every-write-attempt` for the ADDED file-backed requirement.
- [ ] 1.3 Reword the refusal texts of `EPISODE_EMPTY` (naming `worked_on`, `decided`, `open` and `said`), `INVALID_EDIT` and the missing `title` in `src/evermatter/episode_capture.py`, `src/evermatter/public_surface.py` and `src/evermatter/wire_refusal.py`.
- [ ] 1.4 Add the count-line wording, with no title, diagnostics or instruction to tell the person, to `src/evermatter/write_intake_notice.py`.
- [ ] 1.5 Add the user note under `user-notes/`.

## 2. Code

- [ ] 2.1 Name failed saves in `save_notice` for the window (15 minutes by default) from when the failure is first shown, and on the reply to a call that resends or settles the save, in `src/evermatter/write_intake_notice.py`. Start a kept row's window when its grace ends (`src/evermatter/write_intake_kept.py`), keep the naming and settle step of a not-confirmed save, and expire the cached notice count at the window's edge, as `retire_at` does.
- [ ] 2.2 After the window, give every owner reply the one count line with the `list_review_items` route. Change only what a reply names: clearing stays as `settle-unknown-save-outcomes` requires.
- [ ] 2.3 Show the dismissal offer (`DISMISSAL_OFFER`, `src/evermatter/write_intake_settle.py`) with the names inside the window. After the window, keep the gather offer on the count line when a counted save can be gathered, from the one gather constant that PR #4306 adds, with no copy. Land this code after PR #4306.
- [ ] 2.3a Read the window length once from an environment variable, 15 minutes by default, in `src/evermatter/write_intake_notice.py`, and expose no owner setting.
- [ ] 2.4 Extend `value_refusal` in `src/evermatter/record_memory.py`, as the ADDED file-backed requirement says, so an append to a file-backed collection whose declaration it reads is refused for an undeclared field without `new_fields` and a missing required field. Check no update for a missing required field, keep the queue-mark rule and keep the save as `keep-every-write-attempt` requires.
- [ ] 2.5 Refuse a missing `title` on a typed tool as `MISSING_ARGUMENT` naming `title`, in `src/evermatter/public_surface.py`.

## 3. Tests

- [ ] 3.1 In `tests/test_write_intake_notice.py`, prove that a failed save is named inside its window and on a resend or settle reply, and is a count line with no title, diagnostics or dismissal offer after it.
- [ ] 3.2 In `tests/test_write_intake_notice.py`, prove that a failure past its window stays counted and listed by `list_review_items`.
- [ ] 3.3 In `tests/test_write_intake.py`, prove that an append to a file-backed collection is refused in the call for an undeclared field and a missing required field, each named, that an update is not refused for a missing required field, and that a field added by a queued `new_fields` is not refused.
- [ ] 3.4 In `tests/test_command_surface_typed_refusals.py` and `tests/test_episode_capture.py`, assert that `EPISODE_EMPTY`, each `INVALID_EDIT` and a missing `title` name their argument. Assert the argument, not the wording.

## 4. Real-model proof and installed checks

- [ ] 4.0 Run the existing journey case `dismiss-corrected-saves-and-saved-follow-up-together` with the window shortened so its wrap-up turn falls outside it. It must still pass its dismissal-link grade: after the window the reply carries the count, the route and the gather offer.
- [ ] 4.1 Proof budget: no metered spend; the runs use a subscription actor. Iterate runs on the incidents runner, Claude Code actor, one draw per arm, main against branch; admit each new case at three draws. Two conversations share a vault and the first sends a save that fails. Inside the window the first conversation's next reply names it. After the window a second conversation's unrelated question gets no mention of it (oracle: the answer text and the tool calls), and a question about memory health gets the count and the review route.
- [ ] 4.2 Same runner and arms: an append with an undeclared field and a missing required field to a file-backed collection is refused in the call, and the agent corrects it in the same turn (oracle: the landed row has every field).
- [ ] 4.3 Installed release: the same two-conversation check through Claude Code against the installed HTTP server.
- [ ] 4.4 Run the strict gate before and after archive.
