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

The README, the assistant guide and the Cloud plugin distribution guide SHALL name the `codex-hooks`, `antigravity` and `grok` editions as the Cloud setup for Codex, Antigravity and Grok Build, keep the always-on rule file as the setup for older Antigravity clients, and state each client's limits.

#### Scenario: A Codex Cloud user follows the README
- **WHEN** a person reads the Codex section for Evermatter Cloud
- **THEN** it gives the marketplace and install steps for the `codex-hooks` edition, the hook trust step and the re-trust step after updates

#### Scenario: An Antigravity Cloud user follows the README
- **WHEN** a person reads the Antigravity section for Evermatter Cloud
- **THEN** it gives the install step for the `antigravity` edition at a release, the minimum client versions, says to replace an older Evermatter entry, and gives the always-on rule file for older clients

#### Scenario: A Grok Build Cloud user follows the README
- **WHEN** a person reads the Grok Build section for Evermatter Cloud
- **THEN** it gives the pinned install step with `--trust`, the enable step, and says that recall rests on the skill and the server's instructions while the hooks check saves

### Requirement: Antigravity has a Cloud plugin

The Cloud plugin build SHALL produce an `antigravity` edition: an Agent Plugin with the Cloud MCP server, the Evermatter skills and a native `hooks.json` whose state lives under the user's home directory and is keyed on the root conversation.

#### Scenario: The edition installs at a release
- **WHEN** a person installs the `antigravity` edition at a release
- **THEN** the hooks that run are that release's hooks

### Requirement: Antigravity carries the activation text on every person turn

The `antigravity` edition SHALL carry a level-neutral activation text, generated from the hook script, in an always-on plugin rule that never instructs more than the saved level allows, and its `Stop` hook SHALL act only in the root conversation.

#### Scenario: A turn with several model calls
- **WHEN** one person message leads to three model calls
- **THEN** the turn sees the activation text through the rule, and the root conversation's Stop records one turn mark

#### Scenario: A person who saved off
- **WHEN** the saved level is `off` and, on a fresh conversation's first turn, the person asks a work question without asking for memory
- **THEN** the agent may call `read_instructions`, and neither recalls nor saves

#### Scenario: A subagent's save
- **WHEN** a subagent saves through an Evermatter tool
- **THEN** the write counts for the root conversation, and the subagent's Stop asks nothing

#### Scenario: A cancelled turn
- **WHEN** the person cancels a turn
- **THEN** its Stop records no turn mark and asks nothing

### Requirement: Grok Build has a Cloud plugin

The Cloud plugin build SHALL produce a `grok` edition: a Grok Build plugin with the Cloud MCP server, the Evermatter skills and the Evermatter hooks, reading Grok's camelCase hook input.

#### Scenario: A save through the Grok plugin
- **WHEN** the agent in Grok Build saves through an Evermatter tool
- **THEN** the Stop hook counts that write

### Requirement: Directory listings describe what the tools do

The Claude and OpenAI directory editions SHALL describe every tool that saves, edits, deletes, shares or exports, uploads or downloads, generated from the command surface, and SHALL state how recordings and enrolled voices of other people are handled.

#### Scenario: A reviewer reads the listing
- **WHEN** a store reviewer reads the README, manifest or connector text
- **THEN** each tool that saves, edits, deletes, shares or exports, uploads or downloads is named with what it does, and the recordings and voice-enrolment statement is present
