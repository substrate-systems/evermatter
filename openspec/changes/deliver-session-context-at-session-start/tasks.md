## 1. Hook

- [x] 1.1 Add `SESSION_START_BUDGET_SECONDS` (7.0) and the `--session-start` flag to the retrieve hook. The flag runs the session fetch through `_fetch_context` with no continuity token and the session-start budget, and prints the capture policy and the blocks as `SessionStart` context.
- [x] 1.2 Honour `off` and `EVERMATTER_RETRIEVE_NUDGE_DISABLE` before the fetch, and a saved `off` after it. Leave the per-session prompt back-off untouched.
- [x] 1.3 Log one `session start` row per fetch with its outcome.
- [x] 1.4 Render the goals first and the skills last, and keep the whole context under `HOOK_CONTEXT_MAX_CHARS` by cutting parts in the fixed order, on both the prompt and the session-start fetch.

## 2. Installation

- [x] 2.1 Register the Claude `SessionStart` entry (no matcher, `--session-start`, `timeout` 10) in native activation mode, told apart from the other retrieve entries by its flag, and removed by an install of another mode.
- [x] 2.2 Report the entry in the hook check.
- [x] 2.3 Register, report and remove the same entry for Codex, with installer tests and a user note. Count the context cap in UTF-8 bytes on Codex.

## 3. Proof

- [x] 3.1 Hook tests: delivery with the policy first and the stored token, no repeated block on the first prompt, a slow service, `off` and the disable switch, no lane.
- [x] 3.2 Codex: test on the real Codex client whether a `SessionStart` hook's context reaches the first prompt, and record the result in the design.
- [x] 3.3 Installer tests: one entry after two installs, the check passing, removal on another mode.
- [x] 3.4 End to end on interactive Claude Code with the built hook and a running service, at start: the first answer names a goal line from the project's profile. The session-start run on the merged change's final code, in installed Claude Code, delivered the block within the cap, and the first answer quoted a goal line from the project's profile.
- [x] 3.5 Add a user note under `user-notes/`.
- [ ] 3.6 After the release, run the before-and-after measurement in the design and record the result.
- [x] 3.7 Codex, real client: a first prompt waits for a session-start hook that takes seconds, the first answer names a goal line from the project's profile, and the context arrives whole. The installed client waited for the hook, logged the full block before the first prompt, and quoted both checked profile lines in its first answer.
- [ ] 3.8 The same end-to-end check after `/compact`: the first answer after compaction names a goal line from the project's profile.
