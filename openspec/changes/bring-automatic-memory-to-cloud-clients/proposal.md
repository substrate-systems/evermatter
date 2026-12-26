## Why

When a person on Evermatter Cloud sets involvement to `maximal` and saving without asking to `silent`, then works in Codex, Antigravity or Grok Build, recall and episode saves happen only when the person asks for them. Three things cause this:

1. Evermatter ships no lifecycle hooks for Codex, Antigravity or Grok Build on Cloud. The OpenAI package is the ChatGPT directory edition, and OpenAI's public submission refuses hooks. Antigravity gets only an MCP address. The local `evermatter install-hook --client codex --activation-mode mcp` does work against Cloud, but no Cloud setup names it.
2. A hook learns the saved level only from its own REST session fetch. A Cloud install has no REST credential, so the hooks fall back to `balanced`. At `balanced` the capture reminder fires only after a landing: a commit, push, merge, tag or pull request.
3. The episode ask fires only after a landing, at every level. A chat or research session that never commits is never asked, even at `maximal`.

## What Changes

- Add a hooked Codex edition to the Cloud plugin build, installed from a release-pinned marketplace line. It bundles the Cloud MCP server, the skills and the hooks.
- Add an `antigravity` edition (an Agent Plugin with the Cloud MCP server, the skills and native hooks) and a `grok` edition (a Grok Build plugin with the skills and hooks), each installed at a release. Below `maximal` their hooks ask for nothing, because they cannot see a landing; saving then rests on the skill, the rule and the server's instructions. The OpenAI directory edition keeps no hooks.
- The Claude and OpenAI listing text describes every tool that saves, edits, deletes, shares or exports, uploads or downloads, and states how recordings of other people are handled.
- A new `PostToolUse` hook on the Evermatter tools reads the level from the agent's own `read_instructions` result, or from a level that the agent changed with `memory_settings`, and records the agent's Evermatter writes for the Stop hook. Codex code-mode saves stop being invisible.
- A Cloud hook takes any level that the server reports, saved or not, and keeps it for a day. With no level, or one older than a day, it serves the level-neutral text and asks for no save.
- This changes the two Claude editions that people already use, `claude-hooks` and `claude-connector-hooks`. With no level seen yet, or an expired one, their hooks acted at the level in the machine's configuration file, else at `balanced`, and could ask for a save after a landing. They now ask for nothing until the agent next reads the instructions. A person who never saved a level then gets the server's default, `balanced`, as before. Where the hooks refuse the plugin's data folder, because of its write access, its owner or a symlink on its path, they ask for nothing until the person corrects the folder or sets a level in `EVERMATTER_PROMINENCE`.
- The `hook_cadence` statement that agents read limits the machine's configuration and `evermatter prominence` to local installs, and names `memory_settings` for a plugin of a remote account.
- At `maximal` the episode ask counts typed person turns without a landing, with a backoff after unanswered asks. Below `maximal` the landing rule stays.
- Setup documentation names the Antigravity and Grok Build editions, with each client's limits stated. It names the Codex edition only after that edition's real-client proof has passed.
- This change submits nothing to any store or directory. The listings follow in the directory work.

## Capabilities

### New Capabilities

- `cloud-plugin-distribution`: no canonical spec exists yet, and two other active changes also add to this capability. The first of the three to be archived creates the spec, and the later ones add to it. This change adds the `codex-hooks`, `antigravity` and `grok` editions beside the directory and hooked Claude editions.

### Modified Capabilities

- `agent-prominence-control`: a hook learns the level from the agent's own Evermatter tool result through `PostToolUse`. The fallback to the machine's configuration now applies to installs for a local vault only.
- `agent-bootstrap-contract`: the episode ask at `maximal` no longer needs a landing in a person-driven session.

## Impact

- `src/evermatter/cloud_plugins.py`, `plugins/cloud/definition.json`, `plugins/cloud/generated/`, the marketplace files, `README.md`, `docs/ai-assistant-guide.md`, `docs/cloud-plugin-distribution.md`, `src/evermatter/install_hook.py`.
- `plugins/claude-code/hooks/evermatter_retrieve_nudge.py`, `evermatter_capture_nudge.py`, `evermatter_continuation_checkpoint.py`, `evermatter_tool_result.py` (the hook scripts shared by every edition), and `src/evermatter/command_surface.py` as the source of the listing tool lines.
- Real-client proof with only the shipped edition. The Antigravity CLI, against a local server in a throwaway memory, and one Claude Code session run before the merge. Codex, on a subscription, and Grok Build run before any setup text announces their editions. A run against a Cloud test account comes before Antigravity and Grok Build are submitted, because it alone shows the sign-in and where the gateway places the client.
