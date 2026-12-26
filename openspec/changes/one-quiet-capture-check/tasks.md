## 1. Quiet feedback

- [x] 1.1 On Claude Code 2.1.163 or later, send the capture check, the episode ask and the coverage ask through `additionalContext`. Keep the block on Codex and on an older or unknown version. Cover both cloud plugin packages.

## 2. Named sources

- [ ] 2.1 Rewrite the check so that it names the capture setting, calls its listed rules its own, and points at `memory_settings` and `read_instructions`, within 340 bytes and 520 bytes in MCP mode.
  - Reopened. The check did all of this when it was released. Since v0.257.0 a new rule takes the room of the words that call the rules its own. Restore those words, with a test that reads them, in the next release that changes the check's text.
- [x] 2.2 Add the user note.

## 3. Proof

- [x] 3.1 Regenerate the plugin copies and pass the generated-file checks.
- [x] 3.2 In a real Claude Code session, a landing turn shows the check as feedback and no error line.
- [x] 3.3 On a real model in Claude Code, compare the old and new feedback with a landing that has nothing to save. The check fired in every draw of that case. The agent commented after the check and saved nothing with either version.
  - The companion case, `landing-with-an-agreed-rule-in-passing`, verified ordinary capture. The agent saved the rule during the commit turn, so the check did not run. The case description predicts that the check runs. The trace shows that it stayed quiet. Whether the new feedback recovers a rule that was still unsaved at Stop remains unverified.
- [x] 3.6 A headless run gets no text, also when it lands work and names a file. The variable turns the checks on, and the benchmark runner sets it.
- [ ] 3.4 After the release, on an installed client with one registration of the hooks, read back one capture check, shown as feedback.
- [ ] 3.5 Compare two weeks: the one before v0.252.1, and the first one after the release that closes 2.1. The check's text, and what counts as a save, changed between those releases, so an earlier week cannot answer. From that release on, the text and the counting stay as they are for the week. Compare the share of checked turns that a save follows, and report a drop.
  - Count a turn once, however many copies checked it, and only where the capture check itself fired, not the episode ask or the file check.
  - Leave out `claude -p` turns, and count a save by the same rule, in both weeks.
  - The result covers the feedback channel together with the new text. It does not separate them.
