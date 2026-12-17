## Why

A session that works in one repository while its working folder is another gets the wrong goals. A recall names one repository, the working folder's, and the hook sends it only when a prompt is submitted. An agent that works in another repository's worktree, through shell commands or subagent lanes, is served its working folder's profile, so the other repository's goal lines never reach its plans or review briefs. A goal can only be held against work it reaches.

## What Changes

- A recall can name the repositories its work touches in a new `repositories` list, beside the existing `repository`. The service serves the profiles of each named repository's project, most recently touched first, within the existing subject-domain cap.
- A subject domain that the cap or the budget cuts is listed in `omitted` instead of being dropped silently. This also changes single-repository responses.
- The Claude Code and Codex hooks find touched repositories from the directories the session actually worked in: each transcript record's working directory, the hook payload's, and the session's lane transcripts. Command text is never parsed. On Codex and for lanes this finds little today, because their records keep the directory they started in; that limit is stated and measured.
- In MCP activation mode, where the hook already runs after each tool call, the hook delivers a newly entered repository's profile lines mid-turn; the continuity token keeps a held profile from being sent twice.
- The server instructions and the `recall_context` description tell a tool-only client to pass the repositories its task touches.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `domain-profiles`: working subjects come from every repository a maps request names; cut subject domains are listed; the hook names and delivers touched repositories.

## Impact

`recall_context`, `activate`, the REST door and their generated schemas gain `repositories`. The hook and its generated copies extend the existing conversation-tail reader and keep no new state. An older service rejects the new field; a new fallback rung drops only `repositories`, so today's single-repository profile keeps working during version skew. This change delivers goals to the work; requiring them at merge belongs to merge and review tooling, which can already pass a pull request's repository to `recall_context`.
