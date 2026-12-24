## Why

Antigravity has the Evermatter connection, the skills, an always-on rule and one ask for a recap. Claude Code has more: a text before each message, the profile when a session starts, a reminder after work that landed, and the check for files that helpers wrote. A person who uses Antigravity therefore gets a weaker memory.

The earlier design left these out, because the client's documentation named no hook that adds text, and no run could show one. Antigravity CLI 1.6.3 has such hooks, and it runs against a local stand-in model. So each hook can be built and proven without a Google account.

## What Changes

- A hook adds the activation text to each message that a person sends, at the saved level.
- For a self-hosted Evermatter, a hook adds the session context and the whole profile when a conversation starts, and again after Antigravity shortened it. `evermatter install-hook --client antigravity` installs these hooks.
- The capture hook reads Antigravity's transcript. It reminds after work that landed, and it names helper files that nobody kept.
- When the plugin is older than the server, the person is told once per server version, with the one line that updates it.
- The guide gives the one-line install.
- A test runs the real client against a stand-in model, where the client is installed.

## Capabilities

### Modified Capabilities

- `cloud-plugin-distribution`: what the Antigravity edition does at a message, at a start, at the end of a turn and for an update.
- `generated-artifact-adoption`: the check for helper files also runs in Antigravity.

## Impact

- `src/evermatter/_hooks/`: one new module, `evermatter_antigravity.py`, and readers in the capture and tool-result hooks.
- `src/evermatter/cloud_plugins.py` and `src/evermatter/install_hook.py`.
- `docs/ai-assistant-guide.md`, the edition's readme, and one user note.
- No new tool, no change in a server reply, no stored data. Claude Code, Codex and Grok Build keep their behaviour.
- On Cloud, no client gets the profile from a hook when a session starts, Claude Code included, because the hooks hold no credential there. The connector brings it to every client later (task 6.4 of `print-the-whole-profile-at-session-start`).
