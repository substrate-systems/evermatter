## 1. The question check (after the recall-accuracy change that (`serve-standing-rules`) merges)

- [x] 1.1 Add the `--question-check` path: skip unless the session's activation packets carried a `standing_rules` block (kept for the session), join the questions and option labels, recall within `QUESTION_CHECK_BUDGET_SECONDS` (door budget plus 1 s), deny when the `standing_rules` block holds an item with `shares_turn_terms: true`, and pass on every failure.
- [x] 1.2 Record a deny in the session's state, and clear it on the next `UserPromptSubmit`.
- [x] 1.3 Register the `PreToolUse` entry for Claude in native mode, told apart by script and flag, with its timeout derived from the budget.
- [x] 1.4 Add one sentence to the client instructions: recall with the question as the turn before asking the person to choose.

## 2. Session-start follow-ups (after that change merges)

- [x] 2.1 Count the vocabulary delta in the cap fit.
- [x] 2.2 Remove the session-start entry by script and flag, and derive the entry timeouts from the hook's budget constants.
- [x] 2.3 Correct the session-start change's proposal text, and name its end-to-end run.
- [x] 2.4 Remove the single-valued `render` variable.

## 3. Proof

- [x] 3.1 Unit tests: deny on a standing item that bears on the question, no deny on one that does not or on a position, `unchecked` named in the reason, the per-prompt reset, the fail-open paths, the installer entry.
- [x] 3.2 Move the regression fixture's decision to a `[decision]` observation on a compiled note, among a dozen other standing units on the subject.
- [ ] 3.3 Real-model run of four cases: decided, open question, revisited decision, decided with hooks disabled; report the wrong-fire rate; more than one wrong fire in ten open-question runs fails the change.
- [ ] 3.4 Real Claude Code run of the incident's shape once the standing marker ships.

## 4. Delivery

- [ ] 4.1 User note, full blind review, merge, release, archive.
- [ ] 4.2 After release, count correct denies and wrong fires (the agent asked anyway, or the person corrected the applied decision) with the transcript reader; above the wrong-fire line, stop registering the entry in the next release.
