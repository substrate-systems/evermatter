# Tasks

"Before" is the build that this change stands on: `keep-owed-lines-longer-than-later-leads` with `keep-an-idea-said-in-passing`. The recorded look-ups and the agenda put into them are those of the first change. Measured numbers stay out of the repository; a task says only whether its limit was met.

## 1. The base

- [ ] 1.1 Rebase on the batch that changes `write_intake_recall.py`, `recall_fit.py` and `recall_summary.py`, on the change that takes `_REDEEM_STEP` away, and on `keep-an-idea-said-in-passing`. Verify that the tests of the three pass before this change adds anything.
- [ ] 1.2 Compare each MODIFIED block of this change with the text of the change that it restates, and take over what moved since.

## 2. The place of the key: tests first

- [ ] 2.1 `tests/test_recall_reply_fits.py`: replace `test_the_saving_policy_keeps_durable_in_every_form_except_off` with three tests. The whole block and the block without `rules` carry the key at `silent` and `advisory`; the shortest form carries it where it fits; no form carries it at `off`. Verify that the second fails before the change.
- [ ] 2.2 `tests/test_recall_owed_lines.py`: put the key into the test of the complete order, between the owed profile entries and the first half of the stance, for going and for coming back. Verify that it fails before the change.
- [ ] 2.3 Set the sizes in `tests/test_recall_reply_fits.py` back to those before the key (1,820 to 1,650, 1,920 to 1,750, and the two calls with 6,170). Verify that each reply succeeds at its old size, and that each fails before the change.
- [ ] 2.4 Four tests of `tests/test_recall_reply_fits.py` are set to a size at which a number in a record, a skill for the turn or the agreed follow-ups just fit without the key. Those go before the key, so give each test the room of the key and keep what it asserts. In `tests/test_recall_owed_lines.py`, put the key into the rank that the test of the day's dates compares.
- [ ] 2.5 Test that the dates of the day's items give way to the key as to an owed line, that a caller who holds the stance and the policy keeps them, and that a missing key never appears in `limits` as a missing line.

## 3. The place of the key: the code

- [ ] 3.1 `src/evermatter/recall_fit.py`: make the key a step after the owed profile entries. The shortest form is built without it and gets it back when the step is undone, with the keys in the order of the whole block. Verify 2.1 to 2.5.
- [ ] 3.2 Measure on the recorded look-ups with the agenda put in, for ordinary and for long rows. Limits at the default size: the key in at least 85 of 100 replies in each group, and no wish, rule, first lead or second lead lost against the build without the key. At every other size: no such loss, and no reply that becomes a refusal.

## 4. The short field: tests first

- [ ] 4.1 `tests/test_write_intake_notice.py`: one test for each state, at the text that the server sends: old failures alone, an unconfirmed save, queued saves, both counts, one refused save in its window, one kept save in its window with its whole `redeem` call, two saves in the window, a title and a reason over their limits, an unconfirmed save past the window, the kept saves full, one read unknown, both reads unknown, and a caller with a block but no notice. Verify that each fails before the change.
- [ ] 4.2 Test the choice of the form: a reply with room keeps the whole notices; a reply that lacks only the longer text of the policy has the short field; a reply that is whole beside the short field alone keeps the short field and has no `omitted`.
- [ ] 4.3 Test that no reply asks to send an unconfirmed save again without a look first, and that no state gives a zero for a number that was not read. `tests/test_read_door_shadow.py` names the forms that go: move its cases to the short field or delete them with the form.
- [ ] 4.4 Test that a cut recall changes nothing: the reply to the next save, the next recall with room, the recall in full detail and the review each hold what they hold without it.
- [ ] 4.5 `tests/test_read_door_recall.py` and `tests/test_read_door_shadow.py`: compare two short fields, a short field with whole notices, and two unknown states. Equal, different and undecided each have a case, and `user_summary` is compared without what it says of saves.

## 5. The short field: the code and the proofs

- [ ] 5.1 `src/evermatter/write_intake.py` and `write_intake_notice.py`: give the block's facts a count of unconfirmed saves, and find the newest save inside the window, an unconfirmed one from the time its outcome was lost.
- [ ] 5.2 `src/evermatter/write_intake_recall.py`: build the short field and its reader. Delete the forms between and all that only they use. `command_surface.py` fits beside the whole notices, and when something is cut, once more beside the short field. Verify 4.1 to 4.5.
- [ ] 5.3 Measure the short field on the recorded look-ups with the agenda put in, on a day full of plans and on a light one. Limit: the wishes in every look-up with no named save, with one, and in the unknown state. Record each state that misses the limit and what it costs. Together with the key, no group holds fewer wishes, profiles or second leads than the build before has beside its own notices.
- [ ] 5.4 With a model, before the release, together with the check of `keep-an-idea-said-in-passing`: state the cost first. The cases are a recall after a save that failed a minute ago, a recall beside old failures, and a request to send a save again whose outcome is not known. Limits: the person hears of the new failure in the first, hears nothing of the old ones in the second, and the assistant looks before it sends in the third.

## 6. Delivery

- [ ] 6.1 Add the user note. Regenerate the derived artifacts.
- [ ] 6.2 Run the tests of the changed modules, the strict OpenSpec gate and the privacy gate. Get a blind review from a session that did not write the change.
- [ ] 6.3 Archive after `settle-saves-in-the-sending-conversation`, `keep-owed-lines-longer-than-later-leads` and `keep-an-idea-said-in-passing`, because this change modifies requirements that they add. Refresh every restated block from the canonical spec before that, and unite the two texts of "Every reply says what may be saved unasked". Run the strict gate before and after the archive.
