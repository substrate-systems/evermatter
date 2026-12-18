## 1. Service

- [x] 1.1 Add `repositories` (list of at most 4 strings of at most 512 characters) to `recall_context`, `activate` and the REST door; reject other values with an error that names the limit. Regenerate the MCP schema fixture.
- [x] 1.2 Resolve working subjects over `repositories` in order, then `repository`, then the workspace key, then the workspace folder, each project once.
- [x] 1.3 List subject domains cut by the cap or the budget in `omitted` (domain_profiles.py ~196).
- [x] 1.4 Tests: two repositories serve two profiles in order; the cap lists the cut one; five are refused before any read; an older service's refusal leaves the single-repository profile.
- [x] 1.5 Serve the named subjects' profiles when the request budget cannot afford the turn's selection (merge checks over REST on a slow host got `unavailable`).

## 2. Hooks

- [x] 2.1 Extend the existing conversation-tail reader to collect working directories (Claude record `cwd`, Codex `turn_context` `cwd`, payload `cwd`, lane transcripts under `subagents/`), resolve keys with a per-directory cache, at most 4; send `repositories` on the hook's fetch; add a first fallback rung on the REST ladder, the native session fetch and the CLI path that retries once without `repositories` on a refusal (any HTTP 400, since the REST lane returns no body; any non-zero CLI exit), and send `repositories` only when it names a key beyond `repository`; call the tail reader on the native session-only path. Regenerate the hook copies.
- [x] 2.2 Install one Claude Code `PostToolUse` entry in MCP mode with its own flag and the filter `Bash(cd *)`, check it with the other entries, and remove it on another mode. When the directory after the call resolves to another key than the directory where the same call began, it makes one fetch through the existing session path with the session's touched repositories (the new key first) and the continuity token, renders everything that path serves into the tool result's context and saves the token as that path does. A lane's call makes no fetch. No new state.
- [x] 2.3 Tests on fixtures shaped from real Claude and Codex transcripts with invented repositories: a `cd` into another worktree adds its key; a lane's directory adds its key; command text adds nothing; an unreadable tail sends the working folder alone; a run of calls in one repository makes one fetch; a return to a held profile adds nothing; a lane's call leaves the goals for the main agent; an older service's refusal keeps the working folder's profile on all three paths.

## 3. Instructions

- [x] 3.1 Server instructions and the `recall_context` description: pass the repositories the task touches, as remote URLs.

## 4. Proof

- [ ] 4.1 Measure prompt-time hook wall time, the added entry's wall time per `cd` call (the switch check reads the transcript and lane tails) and per repository switch, switches per session and served profile bytes, before and after, on the same transcript fixtures.
- [ ] 4.2 Replay the cross-repository shape on real clients: a Claude Code session in one bound repository works through shell commands and a lane in another bound repository's worktree; record whether the other profile arrives mid-turn (MCP mode) and at the next prompt. Repeat on Codex.
- [ ] 4.3 Record whether a tool-only client passes `repositories` from the instruction text alone, as measured.
