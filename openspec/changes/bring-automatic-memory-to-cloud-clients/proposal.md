## Why

A person on Evermatter Cloud sets involvement to `maximal` and saving without asking to `silent`, then works in Codex or Antigravity. Recall and episode saves happen only when the person asks for them. Three things cause this:

1. Evermatter ships no lifecycle hooks for Codex or Antigravity on Cloud. The OpenAI package is the ChatGPT directory edition, and OpenAI's public submission refuses hooks. Antigravity gets only an MCP address. The local `evermatter install-hook --client codex --activation-mode mcp` does work against Cloud, but no Cloud setup names it.
2. A hook learns the saved level only from its own REST session fetch. A Cloud install has no REST credential, so the hooks fall back to `balanced`. At `balanced` the capture reminder fires only after a landing: a commit, push, merge, tag or pull request.
3. The episode ask fires only after a landing, at every level. A chat or research session that never commits is never asked, even at `maximal`.

## What Changes

- Add a hooked Codex edition and an Antigravity edition to the Cloud plugin build. Each bundles the Cloud MCP server, the skills and the hooks. The OpenAI directory edition keeps no hooks and points Codex users to the hooked edition, as the Claude directory edition already does.
- Cloud hooks learn the person's saved level without a REST credential. The design chooses the mechanism.
- At `maximal` the episode ask counts substantive person turns without a landing. Autonomous runs keep the landing rule.
- Setup documentation for Codex and Antigravity on Cloud names the hooked editions and keeps the standing-instruction block as the fallback for clients without hooks.

## Capabilities

### New Capabilities

- `cloud-client-hooks`: Cloud editions with lifecycle hooks for Codex and Antigravity, and how their hooks learn the saved level.

### Modified Capabilities

- `agent-prominence-control`: a hook without a REST lane resolves the saved level from the source the design chooses.
- `agent-bootstrap-contract`: the episode ask at `maximal` no longer needs a landing in a person-driven session.

## Impact

- `src/evermatter/cloud_plugins.py`, `plugins/cloud/definition.json`, `plugins/cloud/generated/`, the marketplace files, `README.md`, `docs/ai-assistant-guide.md`.
- `plugins/claude-code/hooks/evermatter_retrieve_nudge.py`, `evermatter_capture_nudge.py`, `evermatter_continuation_checkpoint.py` (the hook scripts shared by every edition).
- Possibly the server's activation or recall reply, depending on the level design.
- Real-client proof: fresh Codex sessions with only the shipped setup, against a server on the Cloud tool surface without a REST credential.
