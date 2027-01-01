## 1. Quiet feedback

- [x] 1.1 On Claude Code 2.1.163 or later, send the capture check, the episode ask and the coverage ask through `additionalContext`. Keep the block on Codex and on an older or unknown version. Cover both cloud plugin packages.

## 2. Named sources

- [x] 2.1 Rewrite the check so that it names the capture setting, calls its listed rules its own, and points at `memory_settings` and `read_instructions`, within 365 bytes and 545 bytes in MCP mode. A test reads the words that call the rules its own, because a later rule took their room once.
- [x] 2.2 Add the user note.
- [x] 2.3 End each text that continues a turn with the line on one short closing line, and leave it out of a deferred reminder.

## 3. Proof

- [x] 3.1 Regenerate the plugin copies and pass the generated-file checks.
- [x] 3.2 In a real Claude Code session, a landing turn shows the check as feedback and no error line.
- [x] 3.3 On a real model in Claude Code, compare the old and new feedback with a landing that has nothing to save. The check fired in every draw of that case. The agent commented after the check and saved nothing with either version.
  - The companion case, `landing-with-an-agreed-rule-in-passing`, verified ordinary capture. The agent saved the rule during the commit turn, so the check did not run. The case description predicts that the check runs. The trace shows that it stayed quiet. Whether the new feedback recovers a rule that was still unsaved at Stop remains unverified.
- [x] 3.6 A headless run gets no text, also when it lands work and names a file. The variable turns the checks on, and the benchmark runner sets it.
- [x] 3.7 On a real model in Claude Code, a turn that lands work after a full answer: compare the texts with and without the closing line. The save still happens, and the agent does not repeat its answer.
- [x] 3.4 After the release, on an installed client with one registration of the hooks, read back one capture check, shown as feedback.
- [x] 3.5 Compare two weeks: the one before v0.252.1, and the first one after the release that brings 2.3. The check's text, and what counts as a save, changed between those releases, so an earlier week cannot answer. From that release on, the text and the counting stay as they are for the week. Compare the share of checked turns that a save follows, and report a drop.
  - Count a turn once, however many copies checked it, and only where the capture check itself fired, not the episode ask or the file check.
  - Leave out `claude -p` turns, and count a save by the same rule, in both weeks.
  - The result covers the feedback channel together with the new texts, and a file check can join the capture check in the later week. It does not separate them, so a small drop can stay hidden.
  - Result: the share fell. The check also fired far more often in the later week, and the earlier week held few sessions, so the fall does not show that the check works worse.
