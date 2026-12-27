# Tasks

"Before" is the build that this change stands on: `keep-owed-lines-longer-than-later-leads` with `keep-an-idea-said-in-passing`. "Today" is the first of the two without the key `durable`. The recorded look-ups and the agenda put into them are those of the first change. A **wish** is a stance line in the first half of the stance's own bound. Measured numbers stay out of the repository; a task says only whether its limit was met.

## 1. The base

- [ ] 1.1 Rebase on the batch that changes `write_intake_recall.py`, `recall_fit.py` and `recall_summary.py`, on the change that takes `_REDEEM_STEP` away, and on `keep-an-idea-said-in-passing`. Verify that the tests of the three pass before this change adds anything.
- [ ] 1.2 Compare each MODIFIED block of this change with the text of the change that it restates, and take over what moved since. Read the table "Requirements that this shape touches or leaves" in `design.md` again against the text that moved.

## 2. The place of the key: tests first

- [ ] 2.1 `tests/test_recall_reply_fits.py`: replace `test_the_saving_policy_keeps_durable_in_every_form_except_off` with three tests. The whole block and the block without `rules` carry the key at `silent` and `advisory`; the shortest form carries it where it fits; no form carries it at `off`. Verify that the second fails before the change.
- [ ] 2.2 `tests/test_recall_owed_lines.py`: put the key into the test of the complete order, between the owed profile entries and the first half of the stance, for going and for coming back. Verify that it fails before the change.
- [ ] 2.3 Set the sizes in `tests/test_recall_reply_fits.py` back to those before the key (1,820 to 1,650, 1,920 to 1,750, and the two calls with 6,170 to the default size of 6,000). Verify that each reply succeeds at its old size, and that each fails before the change.
- [ ] 2.4 Four tests of `tests/test_recall_reply_fits.py` are set to a size at which a number in a record, a skill for the turn or the agreed follow-ups just fit without the key. Those go before the key, so give each test the room of the key and keep what it asserts.
- [ ] 2.5 Test a day with plans on which the key fits only without the dates of the day's items: the dates stay and the key goes. Test the same day with an owed line missing, once without the key and once because the key took its room: the dates go for the line. Test that a missing key never appears in `limits` as a missing line.

## 3. The place of the key: the code

- [ ] 3.1 `src/evermatter/recall_fit.py`: make the key a step after the owed profile entries, and keep it out of the comparison that decides on the dates of the day. The shortest form is built without it and gets it back when the step is undone, with the keys in the order of the whole block. Verify 2.1 to 2.5.
- [ ] 3.2 Measure on the recorded look-ups with the agenda put in, for ordinary and for long rows, against today. Limits at the default size: the key in at least 85 of 100 replies in each group, and no wish, rule, first lead or second lead lost. At every other size: no such loss, and no reply that becomes a refusal. Record how many replies lose the third lead, a later stance line, an owed profile entry or the dates of the day.

## 4. The notices: tests first

- [ ] 4.1 `tests/test_write_intake_notice.py`: old failures alone give one sentence, at the text that the server sends: with and without failures of other logins; with a block and a notice that count differently; for a failure older than seven days under partial coverage, with and without a notice; for a caller without a notice; for a later sign-in whose block counts none of its own; on the grouped surface, with its own spelling of the call; and when the last login check withholds the block, where the reply stays within its size. Verify that each fails before the change, and that `user_summary` says nothing of saves in each.
- [ ] 4.2 One test for each state that keeps its words, each beside an old failure and alone: a failure inside its window, an unconfirmed save past the window, a landed save inside its window whose follow-up failed, a waiting queued save, a full kept cap, a failure that no login owns yet, one read unknown and both unknown. Each asserts that the reply holds one of today's forms, letter for letter, except for the settle step.
- [ ] 4.3 Test the choice of the form. A wish makes a shorter form step in. A shorter form never costs a rule or one of the first two leads. A reply that is not cut beside the whole notices keeps them, and one that is whole beside the short sentence alone has no `omitted`. In a small reply where no wish fits in any form, the form is the one before the change, also for a caller without a notice.
- [ ] 4.4 Test the settle step: once for three unconfirmed saves that share it, with the lead-in that it is for each of them, in the notice and in the block, once for each group when two steps stand in one notice, the text of today for one save, and in each case every save with its title and its reference.
- [ ] 4.5 Test that a cut recall changes nothing: the reply to the next save, the next recall with room, the recall in full detail and the review each hold what they hold without it.
- [ ] 4.6 `tests/test_read_door_recall.py` and `tests/test_read_door_shadow.py`: two short sentences with different counts differ; two equal ones agree; a short sentence beside whole notices with the same count is undecided. A notice with the settle step once reads back to the same saves as one that repeats it.

## 5. The notices: the code and the proofs

- [ ] 5.1 `src/evermatter/write_intake_recall.py` and `write_intake_notice.py`: build the short sentence and the numbers of the block from the facts of the two reads, with its reader, and give the settle step once. The room of this form counts the unknown block and its sentence in `user_summary` for a login that has a last check, also where the reply has no notice.
- [ ] 5.2 `src/evermatter/command_surface.py`: `fitted_recall` takes the short sentence for old failures alone, and `_finds` compares the rules in force, then the first two leads, then the wishes, before today's counts. Verify 4.1 to 4.6.
- [ ] 5.3 Measure on the recorded look-ups with the agenda put in, on a day full of plans and on a light one, for ordinary and for long rows. The gate: beside old failures alone, with failures of other logins, partial coverage and two digits in both numbers, for a signed login, whose room also covers the withheld block, and for a caller without a last check, every look-up with ordinary rows holds the wish that the look-up of a person without failures holds, on both days. If one misses it, the sentence is too long. For a new failure, an unconfirmed save, several of them and an unknown read there is no limit; record the wishes, the first two leads and the titles before and after, and explain each state that holds fewer wishes, rules or first two leads than today.
- [ ] 5.4 With a model, before the release, together with the check of `keep-an-idea-said-in-passing`: state the cost first. The cases are a recall beside old failures, a recall after a save that failed a minute ago whose title gave way, a request to send three saves again whose outcome is not known, with the settle step once, and the question whether the person's saves went through, beside old failures. Three draws of each case, before and after. Limits, on every draw: the person hears nothing of the old failures in the first and hears that a save failed in the second; the assistant looks at each target before it sends in the third; the person hears the number in the fourth.

## 6. Delivery

- [ ] 6.1 Add the user note. Regenerate the derived artifacts.
- [ ] 6.2 Run the tests of the changed modules, the strict OpenSpec gate and the privacy gate. Get a blind review from a session that did not write the change.
- [ ] 6.3 Archive after `settle-saves-in-the-sending-conversation`, `land-every-valid-save`, `unify-durable-write-receipts`, `keep-owed-lines-longer-than-later-leads` and `keep-an-idea-said-in-passing`, because this change modifies requirements that they hold. Refresh every restated block from the canonical spec before that, and unite the two texts of "Every reply says what may be saved unasked". Run the strict gate before and after the archive.
