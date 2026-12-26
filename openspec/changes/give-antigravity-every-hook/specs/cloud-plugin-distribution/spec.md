## ADDED Requirements

### Requirement: Antigravity hooks carry what changes

The Antigravity hooks SHALL add text only in the root conversation, and only a part that is new for it: the saved level, a waiting reminder, or a notice about an old plugin. After the client shortened the conversation they SHALL add the current level again before the second model call that follows. A hook that fails SHALL leave the conversation unchanged.

#### Scenario: A message that leads to several model calls
- **WHEN** a person's message leads to a tool call and a helper, and the client calls the model several times
- **THEN** the level is added at most once

#### Scenario: The client shortens the conversation inside a turn
- **WHEN** the client shortens the conversation and calls the model twice after it in the same turn
- **THEN** the level is present at the second call

### Requirement: Antigravity reminds after work that landed

At each end of a turn in the root conversation, the Antigravity capture hook SHALL apply the rules of the Claude Code capture hook to the client's log. It SHALL claim neither a landing nor a save for a call without a proven outcome. A background command that still runs SHALL NOT silence it. One message SHALL count as one typed turn, and one landing SHALL lead to at most one reminder to save, however often the client ends a turn for it.

#### Scenario: A commit lands at `balanced`
- **WHEN** a turn at `balanced` ends after a commit that succeeded, and nothing was saved
- **THEN** the hook asks once for a save

#### Scenario: Two background commands end one after the other
- **WHEN** one message starts two background commands, a commit lands and the client ends the turn three times
- **THEN** one typed turn is counted, and the hook asks for a save once

#### Scenario: A failed push beside a passing test
- **WHEN** one model reply runs a push that fails and a test that passes, and the test ends first
- **THEN** the hook claims no landing

#### Scenario: A helper says that a push ended
- **WHEN** a helper's message holds the client's words for a command of the agent that ended well
- **THEN** the hook claims no landing

#### Scenario: The agent saved through a lazily loaded tool
- **WHEN** a commit landed and the agent saved through `call_mcp_tool`
- **THEN** the hook asks for nothing

### Requirement: An old Antigravity plugin says so

When a server reply shows a newer version than the plugin's own, a message SHALL carry one line with the exact update command, at most once in seven days and never at level `off`. The hooks SHALL make no network call for it.

#### Scenario: Several releases in one week
- **WHEN** the server's version rises three times within seven days
- **THEN** the person is told once
