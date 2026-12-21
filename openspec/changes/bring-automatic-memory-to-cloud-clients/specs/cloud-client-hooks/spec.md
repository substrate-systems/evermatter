## ADDED Requirements

### Requirement: Codex has a hooked Cloud edition

The Cloud plugin build SHALL produce a `codex-hooks` edition: a Codex plugin with the Cloud MCP server, the Evermatter skills and a `hooks/hooks.json` that runs the canonical hook scripts with `--client codex --activation-mode mcp`. Its hook state SHALL live under the plugin data directory that Codex provides. The repository's Codex marketplace SHALL list it. The `openai` directory edition SHALL keep no hooks, and its readme SHALL name the `codex-hooks` edition for Codex users.

#### Scenario: A fresh Codex session recalls on its own
- **WHEN** a person installs only the `codex-hooks` edition, signs in, trusts its hooks and asks a question about their own work
- **THEN** the agent calls `recall_context` in that turn without being asked

#### Scenario: The directory edition points to the hooked one
- **WHEN** a person reads the `openai` edition's readme
- **THEN** it says that the edition has no lifecycle hooks and names the `codex-hooks` edition for automatic recall and capture in Codex

### Requirement: Antigravity has a Cloud plugin

The Cloud plugin build SHALL produce an `antigravity` edition: an Agent Plugin folder with the Cloud MCP server in `mcp_config.json`, the Evermatter skills, an always-on `rules/AGENTS.md` that carries the per-turn activation contract, and a `hooks.json` whose `SessionStart` hook asks for `read_instructions` and whose `Stop` hook runs the capture check and the episode ask. The release SHALL publish the edition as a downloadable archive.

#### Scenario: The rule reaches every turn
- **WHEN** a person installs the `antigravity` edition and asks a question about their own work in a later turn of a conversation
- **THEN** the always-on rule tells the agent to call `recall_context` for that turn

#### Scenario: The Stop hook asks for a capture check
- **WHEN** a substantive Antigravity turn ends at `maximal` and the agent wrote nothing to Evermatter
- **THEN** the `Stop` hook continues the turn with the capture check as its reason

### Requirement: Cloud setup documentation names the hooked editions

The README and the assistant guide SHALL name the `codex-hooks` and `antigravity` editions as the Cloud setup for Codex and Antigravity, keep the standing-instruction block as the fallback for clients without hooks, and name the current Cloud MCP address.

#### Scenario: A Codex Cloud user follows the README
- **WHEN** a person reads the Codex section for Evermatter Cloud
- **THEN** it gives the marketplace and install steps for the `codex-hooks` edition and the hook trust step
