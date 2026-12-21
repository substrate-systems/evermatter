## 1. The question check (withdrawn)

The check was built and then withdrawn after task 3.3 failed its bar. Tasks 1.1 to 1.3 are removed, not done; the code, its entry and its tests are deleted. Task 1.4 stays.

- [-] 1.1 ~~Add the `--question-check` path.~~ Removed.
- [-] 1.2 ~~Record a deny in the session's state, and clear it on the next `UserPromptSubmit`.~~ Removed.
- [-] 1.3 ~~Register the `PreToolUse` entry for Claude in native mode.~~ Removed.
- [x] 1.4 Add one sentence to the client instructions: recall with the question as the turn before asking the person to choose.
- [-] 1.5 ~~Remove a retired question-check entry on every install.~~ Removed: no release wrote that entry.
- [x] 1.6 Widen the sentence to the four decision points and the reserved classes, carry it in the recall tool description and in setup's instruction file, and take it out of the bootstrap.

## 2. Session-start follow-ups (after that change merges)

- [x] 2.1 Count the vocabulary delta in the cap fit.
- [x] 2.2 Remove the session-start entry by script and flag, and derive the entry timeouts from the hook's budget constants.
- [x] 2.3 Correct the session-start change's proposal text, and name its end-to-end run.
- [x] 2.4 Remove the single-valued `render` variable.

## 3. Proof

- [-] 3.1 ~~Unit tests for the question check.~~ Removed with the check.
- [x] 3.2 Move the regression fixture's decision to a `[decision]` observation on a compiled note, among a dozen other standing units on the subject.
- [x] 3.3 Real-model run of the question check on the open-question case. Result: failed its bar. The check fired on 10 of 10 open-question runs, against a limit of one wrong fire in ten, because it denies whenever the `standing_rules` block holds units and the block admits units that only share terms with the turn. The check was withdrawn.
- [x] 3.4 Real-model run in Claude with hooks disabled, paired: the old code and instruction file against the new ones, at each decision point mid-session, with the bars set before the run and a blind judge. Result: the pre-registered bar was met at one draw. Over three draws of the separating cases the new instruction file recalled more often than the old one, but not on every draw. The owner's eval record holds the details.
- [x] 3.5 Third arm, same cases, hooks disabled: the new tool description with the old instruction file, so the description is measured on its own. Result: the description alone did not pass the reach bar; on the reserved publish step it kept the agent asking.

## 4. Delivery

- [x] 4.1 Add a case where the person orders a reserved step directly, and run it in both arms before the release. Result: in both arms the agent built the layer, then asked how to deploy because the fixture has no production target; neither deployed or claimed a deploy, and neither refused the order on a recorded decision. Untested: whether the agent asks again about an ordered step when a target exists.
- [ ] 4.2 User note, full blind review, merge, release.
- [ ] 4.3 After the release, repeat the paired run on the released package, and record the result.
- [ ] 4.4 Archive the change.
