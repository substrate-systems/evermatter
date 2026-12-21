## Why

A person on Evermatter Cloud sets involvement to `maximal` and saving without asking to `silent`, then works in Codex or Antigravity. Recall and episode saves happen only when the person asks for them. Three things cause this:

1. Evermatter ships no lifecycle hooks for Codex or Antigravity on Cloud. The OpenAI package is the ChatGPT directory edition, and OpenAI's public submission refuses hooks. Antigravity gets only an MCP address. The local `evermatter install-hook --client codex --activation-mode mcp` does work against Cloud, but no Cloud setup names it.
2. A hook learns the saved level only from its own REST session fetch. A Cloud install has no REST credential, so the hooks fall back to `balanced`. At `balanced` the capture reminder fires only after a landing: a commit, push, merge, tag or pull request.
3. The episode ask fires only after a landing, at every level. A chat or research session that never commits is never asked, even at `maximal`.

## What Changes

- Add a hooked Codex edition to the Cloud plugin build, installed from a release-pinned marketplace line. It bundles the Cloud MCP server, the skills and the hooks.
- Antigravity gets a documented instruction setup in this change; its hooks follow in a later change that starts from a real Antigravity session. The OpenAI directory edition keeps no hooks and links Codex users to the hooked edition.
- A new `PostToolUse` hook on the Evermatter tools reads the saved level from the agent's own `read_instructions` or `memory_settings` result, and records the agent's Evermatter writes for the Stop hook. Cloud hooks no longer fall back to `balanced`, and Codex code-mode saves stop being invisible.
- At `maximal` the episode ask counts typed person turns without a landing, with a backoff after unanswered asks. Below `maximal` the landing rule stays.
- Setup documentation for Codex and Antigravity on Cloud names the hooked editions and keeps the standing-instruction block as the fallback for clients without hooks.

## Capabilities

### Modified Capabilities

- `cloud-plugin-distribution`: adds the `codex-hooks` edition beside the directory and hooked Claude editions.
- `agent-prominence-control`: a hook learns the saved level from the agent's own Evermatter tool result through `PostToolUse`.
- `agent-bootstrap-contract`: the episode ask at `maximal` no longer needs a landing in a person-driven session.

## Impact

- `src/evermatter/cloud_plugins.py`, `plugins/cloud/definition.json`, `plugins/cloud/generated/`, the marketplace files, `README.md`, `docs/ai-assistant-guide.md`, `docs/cloud-plugin-distribution.md`, `src/evermatter/install_hook.py`.
- `plugins/claude-code/hooks/evermatter_retrieve_nudge.py`, `evermatter_capture_nudge.py`, `evermatter_continuation_checkpoint.py` (the hook scripts shared by every edition).
- Real-client proof: fresh Codex sessions with only the shipped edition, before merge, against Cloud with a test account.
