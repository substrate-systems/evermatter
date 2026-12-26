## Why

Antigravity has the Evermatter connection, the skills, an always-on rule and one ask for a recap. Claude Code has more: the saved level and waiting reminders at a message, the profile when a session starts, a reminder after work that landed, and the check for files that helpers wrote. A person who uses Antigravity therefore gets a weaker memory.

The earlier design left these out, because the client's pages disagree on which hooks a plugin may use, and no run could show it. Antigravity CLI 1.6.3 runs against a local stand-in model. So each hook was tried on the real client, and each can be proven without a Google account.

## What Changes

- A hook adds the saved level, a waiting reminder and a notice about an old plugin, each only when it is new. The always-on rule keeps carrying the activation text.
- The capture hook reads Antigravity's log. It reminds after work that landed, and it names helper files that nobody kept.
- For a self-hosted Evermatter, `evermatter install-hook --client antigravity` installs one plugin with the connection, the skills, the rule and the hooks. Only when the plugin is connected to the service of this machine, its hooks also add the session context and the whole profile when a conversation starts, and again after Antigravity shortened it.
- The guides give the one-line install and update.
- A test runs the real client against a stand-in model. Its result is a condition of a release that changes these hooks.

## Capabilities

### Modified Capabilities

- `cloud-plugin-distribution`: what the Antigravity edition's hooks do, and what its pages say. The change `bring-automatic-memory-to-cloud-clients`, still open, said that the hook asks for nothing below `maximal`; its requirement and its scenario are corrected in the same commit.
- `agent-bootstrap-contract`: the file check runs in Antigravity too.

### New Capabilities

- `self-hosted-antigravity-plugin`: one command installs the plugin for a self-hosted Evermatter.

## Impact

- `src/evermatter/_hooks/`: one new module, `evermatter_antigravity.py`, a reader for the client's log, and changes in the capture and tool-result hooks.
- `src/evermatter/cloud_plugins.py`, `src/evermatter/install_hook.py`, one more packaged template.
- `README.md`, `docs/ai-assistant-guide.md`, `docs/cloud-plugin-distribution.md`, `plugins/cloud/definition.json`, one user note.
- No new tool, no change in a server reply, no stored data. Claude Code, Codex and Grok Build keep their behaviour.
- On Cloud, no client gets the profile from a hook when a session starts, Claude Code included, because the hooks hold no credential there. The connector brings it to every client later (task 6.4 of `print-the-whole-profile-at-session-start`).
- The Antigravity App is not proven. One of its pages lists fewer hooks for a plugin than another. Without the message hook, the App still has the rule, the start and the end of a turn.
