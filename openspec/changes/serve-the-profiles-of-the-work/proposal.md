## Why

A session that works in one repository while its working folder is another gets the wrong goals. A recall names one repository, the working folder's, and the hook sends it only when a prompt is submitted. An agent that works in another repository's worktree, through shell commands, is served its working folder's profile, so the other repository's goal lines never reach its plans or review briefs. A goal can only be held against work it reaches.

## What Changes

- A recall can name the repositories its work touches in a new `repositories` list, beside the existing `repository`. The service serves the profiles of each named repository's project, most recently touched first, within the existing subject-domain cap.
- A subject domain that the cap or the budget cuts is listed in `omitted` instead of being dropped silently. This also changes single-repository responses.
- The Claude Code and Codex hooks find touched repositories from the directories the session worked in: each transcript record's working directory and the hook payload's. Command text is never parsed. A directory change that the client undoes, a `cd` inside a lane and most Codex work are not seen; the design states those limits.
- In MCP activation mode on Claude Code, a new hook entry with a filter for `cd` delivers the entered repository's profile lines mid-turn; the continuity token keeps a held profile from being sent twice.
- The `recall_context` description tells a tool-only client to pass the repositories its task touches. The server instructions do not change.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles`: working subjects come from every repository a maps request names; cut subject domains are listed; the hook names and delivers touched repositories.

## Impact

`recall_context`, `activate`, the REST door and their generated schemas gain `repositories`. The hook and its generated copies extend the existing conversation-tail reader and keep no new state. An older service rejects the new field; a new fallback rung drops only `repositories`, so today's single-repository profile keeps working during version skew. This change delivers goals to the work; requiring them at merge belongs to merge and review tooling, which can already pass a pull request's repository to `recall_context`.
