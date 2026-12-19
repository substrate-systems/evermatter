## 1. One copy

- [x] 1.1 Add the yield rule once and call it from the capture, retrieve and continuation hooks. Cover an equal settings copy, a settings copy in another mode, a wrapper whose Python script is missing, an unreadable settings file, and both plugin packages. Cover the continuation hook's three events, where the prompt hook's mode decides. A copy that yields writes no state.

## 2. Quiet feedback

- [x] 2.1 On Claude Code 2.1.163 or later, send the capture check, the episode ask and the coverage ask through `additionalContext`. Keep the block on Codex and on an older or unknown version.

## 3. Named sources

- [x] 3.1 Rewrite the check so that each group of rules names its source, within a ceiling of 520 bytes in MCP mode.
- [x] 3.2 Add the user note.

## 4. Proof

- [x] 4.1 Regenerate the plugin copies and pass the generated-file checks.
- [x] 4.2 In a real Claude Code session with both copies registered, a landing turn shows one check and no error line.
- [ ] 4.3 On a real model in Claude Code, without metered spend, run two cases: a landing with an unsaved durable decision, and a landing with nothing to save. Draw once with the old check and once with the new one. Then draw the new check twice more. It passes when all three new draws save the decision and none saves anything in the second case. Report how many of the second case's draws comment on the check.
- [ ] 4.4 After the release, update or switch off any installed plugin copy older than this change. Then read back one answer per event on the installed client, the three continuation events included.
- [ ] 4.5 One week after the release, compare the share of checked turns that a save follows with the week before. Count a turn once, however many copies checked it. Report a drop.
