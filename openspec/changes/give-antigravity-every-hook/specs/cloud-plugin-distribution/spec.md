## ADDED Requirements

### Requirement: Antigravity hooks add text at a message

The Antigravity hooks SHALL add the activation text, at the saved level, once for each message that a person sends in the root conversation. They SHALL add nothing in a helper's conversation, for a machine message or at level `off`. A hook that fails SHALL leave the conversation unchanged.

#### Scenario: A message that leads to several model calls
- **WHEN** a person's message leads to a tool call and a helper, and the client calls the model several times
- **THEN** the activation text is added once

#### Scenario: A transcript without a person's row
- **WHEN** the hook finds no row that a person wrote
- **THEN** it adds nothing, and the always-on rule still applies

### Requirement: Self-hosted Antigravity gets the start context

`evermatter install-hook --client antigravity` SHALL install hooks that add the session context and the whole profile when a conversation starts, and again after the client shortened the conversation. The installer SHALL keep every other hook entry of the person.

#### Scenario: The client shortens a conversation
- **WHEN** a conversation of a self-hosted user was shortened and the client calls the model again
- **THEN** the session context and the whole profile are added again

#### Scenario: The Cloud plugin is installed too
- **WHEN** a person runs the installer while the Evermatter Cloud plugin is installed in Antigravity
- **THEN** the installer changes nothing and names the plugin

### Requirement: Antigravity reminds after work that landed

At the end of a turn in the root conversation, the Antigravity capture hook SHALL apply the rules of the Claude Code capture hook to the client's transcript. When it cannot match a tool call with its result, it SHALL claim neither a landing nor a save.

#### Scenario: A commit lands at `balanced`
- **WHEN** a turn at `balanced` ends after a commit that succeeded, and nothing was saved
- **THEN** the hook asks once for a save

### Requirement: An old Antigravity plugin says so

When a server reply shows a newer version than the plugin's own, the next message SHALL carry one line that names the version and the update command, once per server version. The hooks SHALL make no network call for it.

#### Scenario: The server is newer
- **WHEN** `read_instructions` reports a newer version than the installed plugin
- **THEN** the next message carries the notice, and later messages do not until the server's version changes again
