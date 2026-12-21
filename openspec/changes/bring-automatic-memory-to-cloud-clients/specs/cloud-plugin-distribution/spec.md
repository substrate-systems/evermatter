## ADDED Requirements

### Requirement: Codex has a hooked Cloud edition

The Cloud plugin build SHALL produce a `codex-hooks` edition: a Codex plugin with the Cloud MCP server, the Evermatter skills and a `hooks/hooks.json` that runs the canonical hook scripts with `--client codex --activation-mode mcp`, keeps state in the plugin data directory and names a Windows command. This repository's Codex marketplace SHALL list it, and every install line SHALL pin a release. Its package text SHALL NOT say that it has no lifecycle hooks.

#### Scenario: A fresh Codex session recalls on its own
- **WHEN** a person installs only the `codex-hooks` edition, signs in, trusts its hooks and asks a question about their own work
- **THEN** the agent calls `recall_context` in that turn without being asked

#### Scenario: The hooked package says it has hooks
- **WHEN** the build writes the `codex-hooks` readme and manifest
- **THEN** neither says the package lacks lifecycle hooks, and both say to re-trust the hooks in `/hooks` after an update

### Requirement: The OpenAI directory edition stays hookless and links the hooked edition

The `openai` edition SHALL keep no hooks and pass the directory validation, which SHALL run on that edition only. Its readme SHALL keep saying it has no lifecycle hooks and SHALL link the `codex-hooks` edition for Codex users.

#### Scenario: The directory edition points to the hooked one
- **WHEN** a person reads the `openai` edition's readme
- **THEN** it says that the edition has no lifecycle hooks and links the `codex-hooks` edition for automatic recall and capture in Codex

### Requirement: Hooked Cloud editions guard against a second connection

Each hooked Cloud edition's getting-started text SHALL tell the person to remove an existing Evermatter MCP entry, directory edition or locally installed hooks first. A local hook install for a client SHALL skip its hooks while that client's hooked Evermatter plugin is enabled.

#### Scenario: Local hooks step aside for the Codex plugin
- **WHEN** `install-hook --client codex` runs where the `codex-hooks` plugin is enabled
- **THEN** it wires no Evermatter hook and says the plugin carries them

### Requirement: Cloud setup documentation names the hooked editions

The README, the assistant guide and the Cloud plugin distribution guide SHALL name the `codex-hooks` edition as the Cloud setup for Codex, give Antigravity the current Cloud MCP address and the standing-instruction block as an always-on rule file, and state that Antigravity has no Evermatter hooks yet.

#### Scenario: A Codex Cloud user follows the README
- **WHEN** a person reads the Codex section for Evermatter Cloud
- **THEN** it gives the marketplace and install steps for the `codex-hooks` edition, the hook trust step and the re-trust step after updates

#### Scenario: An Antigravity Cloud user follows the README
- **WHEN** a person reads the Antigravity section for Evermatter Cloud
- **THEN** it gives the current Cloud address, says to replace an older Evermatter entry, gives the instruction block as an always-on rule file, says that recall and episode saves happen only when the agent follows it and nothing asks for an episode, and marks sign-in at the current address as unverified
