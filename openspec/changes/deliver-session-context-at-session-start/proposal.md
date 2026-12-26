## Why

In native MCP activation mode, the retrieve hook fetches session context before each prompt: the map, the stance, the skills and the domain profiles of the project the session works in. The hook waits at most `SESSION_CONTEXT_BUDGET_SECONDS` (0.8 s) for that fetch. The service compiles the answer under `ACTIVATION_DOOR_BUDGET_SECONDS` (6 s).

When the service needs longer than 0.8 s for a session fetch, the hook injects only the native activation text, and the session starts without the user's goals for their project. The goals arrive only if the agent calls `recall_context` itself, and coding agents often do not.

A per-prompt budget must stay short, because every prompt pays it. A session start can afford a longer wait. Claude Code sends the first prompt only after its synchronous `SessionStart` hooks finish, and it adds their `additionalContext` before that prompt. A person who opens a session usually takes some seconds to type the first prompt, and the fetch runs during that time.

## What Changes

- The retrieve hook gains a `SessionStart` entry for every source (`startup`, `clear`, `compact`, `resume`, and any later source). In native activation mode, this entry sends the existing session fetch and injects its answer as `SessionStart` context.
- The session-start fetch has its own wall budget, `SESSION_START_BUDGET_SECONDS` (7 s). This is the service's activation budget plus one second for credential discovery and transport. The prompt budget stays 0.8 s.
- The session-start fetch sends no continuity token, because a session start begins a new run of turns. It stores the token and the generations that it receives, as a prompt fetch does. The next prompt's fetch is then served `unchanged` and injects no block again.
- The session-start fetch prints the capture policy first, as a prompt fetch does, and honours the `off` level and the disable switch.
- The installer registers the entry for Claude and Codex in native activation mode and removes it when another mode is installed. Codex runs the hook after the first prompt is submitted, so that prompt waits for the fetch, at most 7 seconds and the hook's own start. The plugin gets no entry, because its hooks carry no activation mode.
- Session context puts the goals first and the skills last. The hook caps it at 10,000 characters on Claude Code or 10,000 UTF-8 bytes on Codex and cuts parts in a fixed order. The cap applies to prompt fetches too.
- This reinforces delivery for Claude Code and Codex through their hooks. Connector-only clients do not change.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `retrieve-inject-hook`: adds the session-start delivery, its budget and its installed entry, and says what the first prompt injects after a session start.

## Impact

- Code: `src/evermatter/_hooks/evermatter_retrieve_nudge.py` (a session-start path that reuses `_fetch_context`) and `src/evermatter/install_hook.py` (one `SessionStart` entry and its check).
- Behaviour: a session whose service answers within 7 s starts with its session context. When the first prompt is sent before the fetch ends, Claude Code holds that prompt until the fetch ends, at most 7 s. Codex runs the hook after the prompt is submitted, so that prompt always waits for the fetch. Every session start pays the interpreter start. Prompt fetches keep their budget and back-off; on Codex they now count the context cap in bytes.
- After a compaction, the session context is injected again. Today the checkpoint hook clears the continuity token at compaction, and the next prompt fetch usually misses its budget.
- Stored data: none.
- Rollback: remove the `SessionStart` entry, or revert the change.
