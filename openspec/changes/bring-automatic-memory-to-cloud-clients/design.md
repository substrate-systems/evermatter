## Context

Facts this design rests on:

- **Shared hook scripts.** The hook scripts live in `plugins/claude-code/hooks/` and serve every hooked client through `--client` (Claude, Codex, Antigravity, Grok).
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

Chosen: one new `PostToolUse` command hook, matched to the Evermatter MCP tools, in every hooked edition (Claude, Codex, Antigravity and Grok).
- It reads the structured tool result, never transcript text: Claude and Codex `tool_response`, Antigravity `result`, Grok `toolResult`.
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
- **`antigravity`**: an Agent Plugin (`plugin.json`, `mcp_config.json` with the Cloud server, the skills, an always-on rule, `hooks.json`, scripts under `scripts/`), generated to `plugins/cloud/generated/antigravity`.
  - Recall: the plugin's always-on rule carries a level-neutral variant of the activation text, kept in the hook script beside the per-level texts and generated into the rule, so the two never drift. A rule is fixed at build time and the hook picks its text per level at run time, so the rule tells the agent to take the level from `read_instructions` and follow it: at `off`, recall only when asked and save nothing unasked; at `light`, recall only for the person's own case; the capture sentence applies at `balanced` and `maximal` only. Before its first recall or save in a conversation, the agent calls `read_instructions`; until that returns a level (on a first turn, after a compaction, or when the call fails) it recalls and saves nothing unasked. It never instructs more than the saved level allows. At `off` the rule still sits in every request; disabling the plugin removes it, which the docs say. Antigravity loads always-on rules on every turn, so each person turn sees the text without a turn-boundary hook. The CLI plugins page lists `PreToolUse`, `PostToolUse`, `SessionStart` and `Stop` as the hooks it runs for plugins, not `PreInvocation`, so no part of the design depends on `PreInvocation`. Subagents may load the rule too; that is a stated limit.
  - State lives in `~/.gemini/evermatter-hooks` (`--client antigravity`), keyed on `rootConversationId`.
  - `PostToolUse` (matcher `mcp_evermatter_.*`, eager server) runs the D1 hook on the native `result` in every conversation, a subagent's included, and records under the root key, so a subagent's save counts for the root conversation. Eager loading puts the Evermatter tool schemas into every request.
  - `Stop` acts only in the root conversation (`conversationId` equals `rootConversationId`). When `terminationReason` is `NO_TOOL_CALL`, `fullyIdle` is true and no continuation is active, it records one turn mark for D3 and, when the ask is due, asks for an episode. Every other Stop finishes without a mark or an ask. Antigravity's Stop payload carries no reply text, so the length gate does not apply there, and a scheduled prompt counts as a turn, bounded by the D3 doubling; both are stated limits.
  - Install: the release archive, unpacked and installed with `agy plugin install <folder>`. A GitHub-URL install is documented only if spike 0.2 shows that it pins a tag and that App synchronisation does not move it to the default branch.
  - Clients older than CLI 1.5.22 or App 2.38 lack `rootConversationId`; for them the docs give the always-on rule file alone, with the same generated level-neutral text, never a fixed level block.
- **`grok`**: a Grok Build plugin generated from the Claude hook set to `plugins/cloud/generated/grok`, with `.mcp.json` for the Cloud server and `.claude-plugin/plugin.json`. Its hooks run with `--client grok`, which reads camelCase input keys, keeps state in `GROK_PLUGIN_DATA`, and matches `evermatter__.*` tools.
  - Recall rests on the skill and the server's instructions, because no Grok hook can add text before a turn; the docs say so.
  - `Stop` acts only when `reason` is `end_turn` and `stopHookActive` is false: it runs the capture check and, at `maximal`, records the turn mark and the episode ask from `lastAssistantMessage`. A cancel, an error or a session end gets nothing. Because the docs name no prompt-text field for `UserPromptSubmit`, the turn mark comes from this Stop, not from typed-text detection; a scheduled prompt then counts, bounded by the D3 doubling.
  - Install: `grok plugin install substrate-systems/evermatter@v<version>#plugins/cloud/generated/grok --trust`, then enable it as the docs say (plugins are off until enabled). The docs give no unpinned marketplace route; spike 0.3 checks the subdirectory form, the enable step and whether a subagent's hooks carry the parent's `sessionId`.
- **Listing disclosures**: the build generates, from the command surface that already sets each tool's read-only and destructive hints, one line per tool that saves, edits, deletes, shares or exports, uploads or downloads, so a new tool cannot be missed. `plugins/cloud/definition.json` adds one hand-written paragraph that is not a tool list: Evermatter starts no recording, transcribes the audio a person saves, and names speakers only from voices the owner enrolls; a person who saves a recording of others, or enrolls another person's voice, tells them first. The Claude and OpenAI readmes, manifests and connector text carry both, and the media skill carries the recordings sentence. The upload contract itself, in which the agent never runs a server-returned script, is another programme's change.
- The `openai` directory edition keeps no hooks and keeps its true "without lifecycle hooks" text. Its readme adds a documentation link for Codex users to the `codex-hooks` edition. This reads the scope's "stops saying 'without lifecycle hooks'" as applying to the package Codex users install, which is `codex-hooks`.
- The build keys release notes and validation by edition: `_validate_openai` runs only on the `openai` edition.
- Each hooked edition's getting-started text tells the person to remove an existing Evermatter MCP entry, the directory edition, a local `install-hook --client codex` and, for Antigravity, the earlier `~/.gemini/config/rules/evermatter.md` rule file first, and `install-hook --client codex` skips its hooks when the `codex-hooks` plugin is enabled, as it already does for the Claude plugin.
- The fallback for Codex users without plugins stays `uvx evermatter@<release> install-hook --client codex --activation-mode mcp`.

### D3. Episode ask at `maximal`

Chosen: at `maximal`, the episode ask counts typed person turns as well as landings.
- On Antigravity and Grok Build, whose prompt hooks give no usable prompt text, the root conversation's ending Stop records the turn mark instead, as their D2 bullets say. There a scheduled prompt counts as a turn; the doubling bounds it, and the docs state it.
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
- The Antigravity docs disagree on plugin hooks: the hooks page describes `PreInvocation` for plugins, the CLI plugins page lists only four hooks. The design uses only the four, and spike 0.2 records what the CLI runs.
- Real-client runs need operator steps, all granted on 2026-12-21: the Cloud canary test account for pre-merge runs, the codex-dev API budget for Codex runs (under $5), and Antigravity CLI and Grok Build sign-ins on the laptop.
