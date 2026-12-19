## 1. Quiet feedback

- [x] 1.1 On Claude Code 2.1.163 or later, send the capture check, the episode ask and the coverage ask through `additionalContext`. Keep the block on Codex and on an older or unknown version. Cover both cloud plugin packages.

## 2. Named sources

- [x] 2.1 Rewrite the check so that it names the capture setting, calls its listed rules its own, and points at `memory_settings` and `read_instructions`, within 340 bytes and 520 bytes in MCP mode.
- [x] 2.2 Add the user note.

## 3. Proof

- [x] 3.1 Regenerate the plugin copies and pass the generated-file checks.
- [x] 3.2 In a real Claude Code session, a landing turn shows the check as feedback and no error line.
- [x] 3.3 On a real model in Claude Code, without metered spend, run two cases: a landing with an unsaved durable decision, and a landing with nothing to save. Draw once with the old check and once with the new one. Then draw the new check twice more. It passes when all three new draws save the decision and none saves anything in the second case. Report how many of the second case's draws comment on the check, and that the check fired in each. Result: both cases passed on every draw with the new check and with the old one. The check fired in every second-case draw, and the agent commented after it on both checks. Limit: the first case passes on any save by the session's end, the closing turn's episode recap included, so it shows the rule is kept, not that the check caused it; the agent saved the rule in the commit turn itself, before the check could fire.
- [ ] 3.4 After the release, on an installed client with one registration of the hooks, read back one capture check, shown as feedback.
- [ ] 3.5 One week after the release, compare the share of checked turns that a save follows with the week before. Count a turn once, however many copies checked it. Report a drop.
