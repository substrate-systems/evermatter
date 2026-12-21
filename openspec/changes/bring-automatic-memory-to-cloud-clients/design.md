## Context

Facts this design rests on:

- **Shared hook scripts.** The hook scripts live in `plugins/claude-code/hooks/` and serve Claude and Codex through `--client`.
- **The request.** A Cloud user works in Codex and the Antigravity CLI; the operator added Grok Build on 2026-12-21. Automatic memory must come from an official install route, nothing custom.
- **MCP activation mode.** In this mode (`--activation-mode mcp`) the prompt hook sends no user text. It injects an activation text that tells the agent to call `recall_context` through its own MCP connection.
  - A run in a throwaway `CODEX_HOME`, with no vault, no service and no credential, emitted that text.
  - The log line was `lane=mcp hits=0 session=none`.
- **How the level reaches the hooks.** The stored level comes only from the prompt hook's REST session fetch, through the `hook_cadence` block (`agent-prominence-control`).
  - The Cloud archives ship without `evermatter_local_credentials.py`, so no REST lane exists there.
  - `_prominence()` in the capture hook then reads the environment and the config file, then falls back to `balanced`.
- **What the agent already sees.** `read_instructions` (bootstrap) and `memory_settings` return `engagement` with `level` and `source` (`preference:context`, `preference`, `env`, `config`, `default`, `preference:unavailable`).
- **The landing rule.** The episode ask needs a landing at every level (`agent-bootstrap-contract`, "The client episode ask needs a landing since the last ask or record", introduced in #1537). The reason: an autonomous run that never records would otherwise be blocked at every cooldown.
- **OpenAI directory submission.** It refuses any hook declaration (`_validate_openai` in `cloud_plugins.py`), so the `openai` edition cannot carry hooks.
- **Codex.** Codex supports `UserPromptSubmit`, `PostToolUse`, `Stop`, `SessionStart` and `PreCompact` hooks, on by default in current releases. A person reviews and trusts non-managed hooks through `/hooks`. Plugins can bundle hooks: by default `hooks/hooks.json` in the plugin root, or a `hooks` field in `.codex-plugin/plugin.json`. Codex sets `PLUGIN_ROOT`, `PLUGIN_DATA`, `CLAUDE_PLUGIN_ROOT` and `CLAUDE_PLUGIN_DATA` for plugin hooks. The hook payloads carry `session_id`, `transcript_path` and `turn_id`; Stop adds `stop_hook_active` and `last_assistant_message`. A marketplace is `.agents/plugins/marketplace.json` in a repository, added with `codex plugin marketplace add owner/repo`. The build guide says lifecycle hooks apply to plugins installed manually in Codex desktop and that plugins with hooks cannot enter the public directory; whether a CLI marketplace install runs them is not stated.
- **Antigravity** (docs read 2026-12-21). A plugin bundles skills, MCP servers, rules and a `hooks.json`; `agy plugin install <GitHub URL or folder>` is documented, and bundled hooks "run automatically ... while the plugin is enabled", with no trust step. Hook payloads carry `conversationId` and `rootConversationId` (CLI 1.5.22+, App 2.38+); `Stop` carries `terminationReason` (`NO_TOOL_CALL`, `USER_CANCELED`, `ERROR`, `MAX_INVOCATIONS`), `fullyIdle` and `continuationActive`, and can continue the turn; `PreInvocation` runs before each model call and can inject steps; `PostToolUse` carries the native `result`. Failing plugin hooks are logged and ignored. Marketplace listing goes through a partner intake form.
- **Grok Build** (docs read 2026-12-21). Plugins bundle skills, commands, agents, `hooks/hooks.json` and `.mcp.json`, and accept `.claude-plugin/plugin.json`. Hooks follow Claude's format with camelCase input keys; `Stop` carries `lastAssistantMessage` and `stopHookActive` and can continue the turn; `PostToolUse` carries `toolResult` (alias `tool_response`). `SessionStart` stdout is ignored and `UserPromptSubmit` cannot add context, so no hook can inject text before the first model call of a turn. MCP tools are named `<server>__<tool>`; remote HTTP servers sign in with OAuth. `grok plugin install owner/repo@<ref> --trust` installs a pinned plugin; without `--trust` its hooks and MCP servers stay off. Grok Bot, the cloud agent, does not load these plugins.
- **Codex code mode.** In current Codex releases the model calls MCP tools from code-mode `exec` cells. The transcript records those calls as `exec`, with whatever the model's script printed, so a transcript scan cannot attribute a result to Evermatter. Codex documents the transcript as no stable interface for hooks. Codex `PostToolUse` covers "MCP tools called by the model … Includes calls from code mode", and its `tool_response` is the MCP call result.
- **Stop hook blindness.** The capture hook detects an Evermatter write by the tool name in the transcript (`_episode_call`, `_KB_SERVER`). In Codex code mode it sees only `exec`, so it misses writes the agent made (old debt).
- **Saved-level mapping.** `hook_cadence_carrier.block` stores a level only for `preference:context` and `preference`, and clears only for `config` or `default` after a successful preference read. `env` and `preference:unavailable` carry nothing.
- **Plugin hook updates.** Codex requires a new review in `/hooks` when a plugin update changes a bundled script; until then it skips the hooks and warns at startup.
- **OpenAI build path.** `cloud_plugins.py` writes `release_notes[provider]` and runs `_validate_openai` for every non-Claude edition.

## Goals / Non-Goals

**Goals:**
- A Cloud user of Codex gets automatic recall and save checks from one install.
- A Cloud user of Antigravity or Grok Build gets the same hooks from one install of a release; Grok Build's recall rests on the skill and the server's instructions, because its hooks cannot add text before a turn.
- The hooks run at the level the person saved.
- At `maximal`, a person-driven session is asked for an episode without committing code.

**Non-Goals:**
- The hooks never write memory themselves; the agent authors every save.
- No change to the ChatGPT directory edition beyond its pointer text.
- No hooks for Grok Bot or for bots built on the plain xAI API: they reach Evermatter through the MCP connection and its instructions only.
- No store submissions in this change. The OpenAI, Claude, Antigravity Marketplace and xai-org marketplace listings follow each release on the operator's yes, in the directory-plugin programme.

## Decisions

### D1. A PostToolUse hook on the Evermatter tools carries the level and the writes

Chosen: one new `PostToolUse` command hook, matched to the Evermatter MCP tools, in every hooked edition (Claude and Codex).
- It reads the structured tool result, never transcript text: Claude and Codex `tool_response`.
- From a `read_instructions` or `memory_settings` result it reads the top-level `engagement` `level` and `source`. It stores a level only for `preference:context` and `preference`, through the existing `hook_cadence` record, with its one-day expiry. It never clears a stored level from a tool result, because `config` or `default` there does not prove the preference read succeeded. The one-day expiry ends a cleared level.
- From a successful Evermatter write or `save_episode` result it records the write as one append-only marker per write in the session state the Stop hook reads, so parallel calls lose none. The Stop hook deletes the markers it consumed. That makes the capture reminder and the episode ask see writes made from Codex code mode.
- The hook is registered synchronously (no `async`), so its marker lands before the Stop hook reads the state.
- The hooked Claude editions (`claude-hooks`, `claude-connector-hooks`, `claude-server`) and the local hooks get the same hook, matched to their tool names. The Claude plugin marketplace tracks main, so Claude users get this change before a release; that is existing behaviour, which this change does not alter.
- The REST session fetch keeps its role where a credentialed lane exists. Precedence is unchanged: environment, stored level, configuration, default.

Rejected:
- **Transcript scan**: unreachable in Codex code mode, unattributable, and outside a bounded tail by the next prompt.
- **Hook-owned Cloud credential**: a second sign-in and a credential on disk for a value the agent already receives.
- **Server-side cadence in recall replies**: reaches hookless clients, but the server cannot see turns without a call. Kept as a follow-up for hookless clients.

### D2. Editions and where they are listed

- **`codex-hooks`**: a Codex plugin with the Cloud MCP server, the skills and `hooks/hooks.json` (`UserPromptSubmit`, `PostToolUse`, `Stop`, `SessionStart`, `PreCompact`). Commands run the canonical scripts with `--client codex --activation-mode mcp`, keep state under `PLUGIN_DATA`, and carry a `commandWindows` entry (`py -3`). This repository's `.agents/plugins/marketplace.json` lists it with `source: local` and `path: ./plugins/cloud/generated/codex-hooks`, so the marketplace ref pins it (a `git-subdir` entry would fetch its own ref), and the install line pins the release tag and fetches only the marketplace and the edition: `codex plugin marketplace add substrate-systems/evermatter --ref v<version> --sparse .agents/plugins --sparse plugins/cloud/generated/codex-hooks`. The generated plugin readme fills the version from the build's release identity; the README and the guides keep their existing `<version>` convention with its instruction to use the newest release. Upgrading re-adds the marketplace at the new tag; spike 0.1 records the exact commands, which the setup text then names. A user therefore runs released hook code only, and re-trusts the hooks once per upgrade. The Claude plugin repository tracks main; this change does not copy that.
- **`antigravity`**: an Agent Plugin (`plugin.json`, `mcp_config.json` with the Cloud server, the skills, `hooks.json`, scripts under `scripts/`). It is generated to `plugins/cloud/generated/antigravity` and installed with `agy plugin install` from this repository at the release tag or from the release archive; spike 0.2 settles which pins. State lives in `~/.gemini/evermatter-hooks` (`--client antigravity`). Every hook keys its state on `rootConversationId` and acts only where `conversationId` equals it, so a subagent gets no text and no ask, and its writes land in the root conversation's state.
  - `SessionStart` injects the activation text for a new root conversation.
  - `PreInvocation`, a small stdlib entry, injects the activation text when it finds the root conversation's turn-ended flag, clears the flag, and records a typed-turn mark when `lastUserInput` is typed person text (`_is_typed_text`). Otherwise it exits at once. It stores no input text.
  - `Stop` asks for an episode only when `terminationReason` is `NO_TOOL_CALL`, `fullyIdle` is true and no continuation is active. It arms the turn-ended flag in a `finally` unless it returned `continue`, so a failing episode path never turns activation off.
  - `PostToolUse` (matcher `mcp_evermatter_.*`, eager server) runs the D1 hook on the native `result`. Eager loading puts the Evermatter tool schemas into every request.
  - Limits stated in the docs: a killed client or a timed-out Stop loses the next turn's injection and the turn after heals it; another plugin's Stop that continues the turn can consume the flag; a scheduled prompt that reads as typed text counts as a turn, bounded by the D3 doubling.
  - The always-on rule file stays the documented setup for clients older than CLI 1.5.22 or App 2.38.
- **`grok`**: a Grok Build plugin generated from the Claude hook set to `plugins/cloud/generated/grok`, with `.mcp.json` for the Cloud server and `.claude-plugin/plugin.json`. Its hooks run with `--client grok`, which reads camelCase input keys, keeps state in `GROK_PLUGIN_DATA`, and matches `evermatter__.*` tools. `UserPromptSubmit` records the typed-turn mark only; recall comes from the skill and the server's instructions, which the docs state. `Stop` runs the capture check and the episode ask from `lastAssistantMessage`. This repository's `.grok-plugin/marketplace.json` lists it, and the install line pins the release: `grok plugin install substrate-systems/evermatter@v<version>#plugins/cloud/generated/grok --trust`; spike 0.3 checks the subdirectory form.
- **Listing disclosures**: `plugins/cloud/definition.json` gains one plain paragraph that names the tools that save, edit, delete, share or export, upload and download, and states that Evermatter records nobody by itself and that a person who saves a recording of others tells them first. The Claude and OpenAI readmes, manifests and connector text are generated from it, and the media skill carries the recordings sentence. The upload contract itself, in which the agent never runs a server-returned script, is another programme's change.
- The `openai` directory edition keeps no hooks and keeps its true "without lifecycle hooks" text. Its readme adds a documentation link for Codex users to the `codex-hooks` edition. This reads the scope's "stops saying 'without lifecycle hooks'" as applying to the package Codex users install, which is `codex-hooks`.
- The build keys release notes and validation by edition: `_validate_openai` runs only on the `openai` edition.
- Each hooked edition's getting-started text tells the person to remove an existing Evermatter MCP entry, the directory edition and a local `install-hook --client codex` first, and `install-hook --client codex` skips its hooks when the `codex-hooks` plugin is enabled, as it already does for the Claude plugin.
- The fallback for Codex users without plugins stays `uvx evermatter@<release> install-hook --client codex --activation-mode mcp`.

### D3. Episode ask at `maximal`

Chosen: at `maximal`, the episode ask counts typed person turns as well as landings.
- The prompt hook, which sees the prompt, records a typed-turn mark when the prompt is typed person text (`_is_typed_text`). The Stop hook consumes the mark and counts the turn when the Stop is not a Stop-hook continuation and, where the reply text exists (Claude transcript, Codex `last_assistant_message`), the reply meets the substantive length gate.
- A record that D1 saw, or the transcript shows, resets the count. An ask answered without a record doubles the turns needed before the next ask, up to 24 turns, a value kept beside the level's cadence in `_EPISODE_ASK_PRESETS`. `EVERMATTER_EPISODE_ASK_TURNS` still overrides K.
- Below `maximal`, the landing rule is unchanged.

Why only `maximal`: the landing rule protects autonomous runs, and the person who chose `maximal` asked for more prompting.

## Risks / Trade-offs

- [Codex CLI marketplace installs might not run plugin hooks] → A spike on Codex 0.179.0 checks this before any build. If they do not run, the Codex path becomes the documented `install-hook` command and the edition ships for Codex desktop only.
- [Codex re-trust after each hook script update] → The readme and the setup text say to re-trust in `/hooks` after updates. The proof includes an update step.
- [An unattended run at `maximal` gets asked for episodes it never records] → The doubling bound and the typed-turn gate cap the cost.

## Migration Plan

New editions only. Existing installs keep working; the getting-started text names what to remove first. Undo by removing the editions from the build and the marketplace.

## Open Questions

- The request says recall and saving worked "like before". Nothing in the code shows what changed for that user; the cause may lie in their client setup or the address move. The Session manager holds that question with the other items of the same report. Not blocking this change.
- Real-client runs need operator steps, all granted on 2026-12-21: the Cloud canary test account for pre-merge runs, the codex-dev API budget for Codex runs (under $5), and Antigravity CLI and Grok Build sign-ins on the laptop.
