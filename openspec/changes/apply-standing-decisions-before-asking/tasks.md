## 1. The question check (withdrawn)

The check was built and then withdrawn after task 3.3 failed its bar. Tasks 1.1 to 1.3 are removed, not done; the code, its entry and its tests are deleted. Task 1.4 stays.

- [-] 1.1 ~~Add the `--question-check` path.~~ Removed.
- [-] 1.2 ~~Record a deny in the session's state, and clear it on the next `UserPromptSubmit`.~~ Removed.
- [-] 1.3 ~~Register the `PreToolUse` entry for Claude in native mode.~~ Removed.
- [x] 1.4 Add one sentence to the client instructions: recall with the question as the turn before asking the person to choose.
- [x] 1.5 Remove a retired question-check entry from the settings on every install for Claude.
- [x] 1.6 Widen the sentence to the four decision points and the reserved classes, carry it in the recall tool description and in setup's instruction file, and take it out of the bootstrap.

## 2. Session-start follow-ups (after that change merges)

- [x] 2.1 Count the vocabulary delta in the cap fit.
- [x] 2.2 Remove the session-start entry by script and flag, and derive the entry timeouts from the hook's budget constants.
- [x] 2.3 Correct the session-start change's proposal text, and name its end-to-end run.
- [x] 2.4 Remove the single-valued `render` variable.

## 3. Proof

- [-] 3.1 ~~Unit tests for the question check.~~ Removed with the check. The installer's removal of the retired entry has its own test.
- [x] 3.2 Move the regression fixture's decision to a `[decision]` observation on a compiled note, among a dozen other standing units on the subject.
- [x] 3.3 Real-model run of the question check on the open-question case. Result: failed its bar. The check fired on 10 of 10 open-question runs, against a limit of one wrong fire in ten, because it denies whenever the `standing_rules` block holds units and the block admits units that only share terms with the turn. The check was withdrawn.
- [x] 3.4 Real-model run of the instruction alone, in Claude with hooks disabled: paired, with and without the widened sentence, at each decision point mid-session, with the bars set before the run. Result: every bar met. With the sentence, the agent recalled at every decision point and applied and cited each settling decision. It made no unsupported "settled" call on an open question, and it asked before a public step.

## 4. Delivery

- [ ] 4.1 User note, full blind review, merge, release, archive.
