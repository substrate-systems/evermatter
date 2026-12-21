## Context

Facts this design rests on:

- **Shared hook scripts.** The hook scripts live in `plugins/claude-code/hooks/` and serve Claude and Codex through `--client`.
- **The request.** A Cloud user works in Codex and the Antigravity CLI.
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
- **Antigravity.**
  - Its native `hooks.json` has `SessionStart`, `PreToolUse`, `PostToolUse`, `PreInvocation`, `PostInvocation` and `Stop`.
  - `SessionStart`, `PreInvocation` and `PostInvocation` inject text through `injectSteps`.
  - `Stop` can continue with a `reason`, which Antigravity injects as a system message.
  - The portable Agent Plugins 1.1.0 format adds `UserPromptSubmit` (App v2.39.0+).
  - Always-on rules (`AGENTS.md` or `GEMINI.md`, and `rules/*.md` with `trigger: always_on`) load on every turn. That includes a plugin's own `rules/AGENTS.md`.
  - An Agent Plugin is a folder with `plugin.json`, `hooks.json`, `mcp_config.json` and `rules/`.
  - A hosted HTTPS MCP server in a plugin signs in through OAuth when the provider supports Dynamic Client Registration. Evermatter Cloud's authorization server publishes a `registration_endpoint` and `client_id_metadata_document_supported: true`.
- **Codex code mode.** In current Codex releases the model calls MCP tools from code-mode `exec` cells. The transcript records those calls as `exec`, with whatever the model's script printed, so a transcript scan cannot attribute a result to Evermatter. Codex documents the transcript as no stable interface for hooks. Codex `PostToolUse` covers "MCP tools called by the model … Includes calls from code mode", and its `tool_response` is the MCP call result.
- **Stop hook blindness.** The capture hook detects an Evermatter write by the tool name in the transcript (`_episode_call`, `_KB_SERVER`). In Codex code mode it sees only `exec`, so it misses writes the agent made (old debt).
- **Saved-level mapping.** `hook_cadence_carrier.block` stores a level only for `preference:context` and `preference`, and clears only for `config` or `default` after a successful preference read. `env` and `preference:unavailable` carry nothing.
- **Plugin hook updates.** Codex requires a new review in `/hooks` when a plugin update changes a bundled script; until then it skips the hooks and warns at startup.
- **Antigravity CLI and plugins.** The build-plugins page lists `SessionStart`, `PreInvocation`, `PostInvocation` and `Stop` for plugin `hooks.json`, with `PreToolUse` and `PostToolUse`. Every native payload carries `conversationId` and `lastUserInput`. `PostToolUse` carries the tool `result`; MCP calls appear as `call_mcp_tool`. The `Stop` payload carries no assistant text or tool list. `agy plugin install https://github.com/<owner>/<repo>` installs from Git. The portable 1.1.0 format (`UserPromptSubmit`, `PostToolUse` with `tool_result`) is documented for the App v2.39.0+ only.
- **OpenAI build path.** `cloud_plugins.py` writes `release_notes[provider]` and runs `_validate_openai` for every non-Claude edition.

## Goals / Non-Goals

**Goals:**
- A Cloud user of Codex or Antigravity gets automatic recall, and the save checks each client's hooks can carry, from one install.
- The hooks run at the level the person saved.
- At `maximal`, a person-driven session is asked for an episode without committing code.

**Non-Goals:**
- The hooks never write memory themselves; the agent authors every save.
- No change to the ChatGPT directory edition beyond its pointer text.
- No per-turn capture reminder on Antigravity, whose Stop payload carries no reply text.

## Decisions

### D1. A PostToolUse hook on the Evermatter tools carries the level and the writes

Chosen: one new `PostToolUse` command hook, matched to the Evermatter MCP tools, in every hooked edition (Claude, Codex, Antigravity).
- It reads the structured tool result, never transcript text: Claude and Codex `tool_response`, Antigravity native `result`.
- From a `read_instructions` or `memory_settings` result it reads the top-level `engagement` `level` and `source`. It stores a level only for `preference:context` and `preference`, through the existing `hook_cadence` record, with its one-day expiry. It never clears a stored level from a tool result, because `config` or `default` there does not prove the preference read succeeded. The one-day expiry ends a cleared level.
- From a successful Evermatter write or `save_episode` result it records the write as one append-only marker per write in the session state the Stop hook reads, so parallel calls lose none. The Stop hook deletes the markers it consumed. That makes the capture reminder and the episode ask see writes made from Codex code mode.
- The hooked Claude editions (`claude-hooks`, `claude-connector-hooks`, `claude-server`) and the local hooks get the same hook, matched to their tool names.
- The REST session fetch keeps its role where a credentialed lane exists. Precedence is unchanged: environment, stored level, configuration, default.

Rejected:
- **Transcript scan**: unreachable in Codex code mode, unattributable, and outside a bounded tail by the next prompt.
- **Hook-owned Cloud credential**: a second sign-in and a credential on disk for a value the agent already receives.
- **Server-side cadence in recall replies**: reaches hookless clients, but the server cannot see turns without a call. Kept as a follow-up for hookless clients.

### D2. Editions and where they are listed

- **`codex-hooks`**: a Codex plugin with the Cloud MCP server, the skills and `hooks/hooks.json` (`UserPromptSubmit`, `PostToolUse`, `Stop`, `SessionStart`, `PreCompact`). Commands run the canonical scripts with `--client codex --activation-mode mcp`, keep state under `PLUGIN_DATA`, and carry a `commandWindows` entry (`py -3`). This repository's `.agents/plugins/marketplace.json` lists it, and the install line pins the release tag and fetches only the marketplace and the edition: `codex plugin marketplace add substrate-systems/evermatter --ref v<version> --sparse .agents/plugins --sparse plugins/cloud/generated/codex-hooks`. The generated plugin readme fills the version from the build's release identity; the README and the guides keep their existing `<version>` convention with its instruction to use the newest release. Upgrading re-adds the marketplace at the new tag; spike 0.1 records the exact commands, which the setup text then names. A user therefore runs released hook code only, and re-trusts the hooks once per upgrade. The Claude plugin repository tracks main; this change does not copy that.
- **`antigravity`**: an Agent Plugin folder with `plugin.json`, the Cloud MCP server in `mcp_config.json` (marked `eager`, so its tools are named `mcp_evermatter_*`), the skills and native `hooks.json`. Eager loading puts the Evermatter tool schemas into every Antigravity request; that cost buys a stable matcher. Each release publishes it as an archive; the person unpacks it and runs `agy plugin install <folder>`, so the installed code is a release.
  - State home: native hook commands get no data directory, and the plugin root is replaced on update. The scripts take `--client antigravity`, which resolves the state home to `~/.gemini/evermatter-hooks` from the user's home directory, under `sh` and `cmd.exe` alike.
  - Turn boundary: no native field tells a new person turn from the next model call of the same turn (`initialNumSteps` grows within a turn). The `Stop` hook therefore arms the next injection: when it lets the conversation finish (it does not continue the turn), it writes a turn-ended flag for that `conversationId`. A small stdlib `PreInvocation` entry injects the activation text when it finds that flag, or no earlier injection for the conversation, and clears the flag; otherwise it exits at once. Each person turn, an identical repeated message included, gets the text once, and later model calls of the same turn get nothing. It stores no input text. Injected steps persist in history, which is why one injection per turn is enough.
  - `PostToolUse` (matcher `mcp_evermatter_.*`) runs the D1 hook.
  - `Stop` runs the episode ask from the session state: it counts distinct user inputs and the writes recorded by D1. It does not run the per-turn capture reminder, because the payload carries no reply text to gate on. The activation text already carries the save rule.
  - No always-on rule: the activation text has one source, the hook script, so the plugin adds no second contract to the instruction-file slot.
- The `openai` directory edition keeps no hooks and keeps its true "without lifecycle hooks" text. Its readme adds a documentation link for Codex users to the `codex-hooks` edition. This reads the scope's "stops saying 'without lifecycle hooks'" as applying to the package Codex users install, which is `codex-hooks`.
- The build keys release notes and validation by edition: `_validate_openai` runs only on the `openai` edition.
- Each hooked edition's getting-started text tells the person to remove an existing Evermatter MCP entry, the directory edition and a local `install-hook --client codex` first, and `install-hook --client codex` skips its hooks when the `codex-hooks` plugin is enabled, as it already does for the Claude plugin.
- The fallback for Codex users without plugins stays `uvx evermatter@<release> install-hook --client codex --activation-mode mcp`.

### D3. Episode ask at `maximal`

Chosen: at `maximal`, the episode ask counts typed person turns as well as landings.
- The prompt hook, which sees the prompt, records a typed-turn mark when the prompt is typed person text (`_is_typed_text`); on Antigravity, the `PreInvocation` entry records it when it consumes a turn-ended flag. The Stop hook consumes the mark and counts the turn when the Stop is not a Stop-hook continuation and, where the reply text exists (Claude transcript, Codex `last_assistant_message`), the reply meets the substantive length gate.
- A record that D1 saw, or the transcript shows, resets the count. An ask answered without a record doubles the turns needed before the next ask, up to the cap in `_EPISODE_ASK_PRESETS` for `maximal`. `EVERMATTER_EPISODE_ASK_TURNS` still overrides K.
- Below `maximal`, the landing rule is unchanged.

Why only `maximal`: the landing rule protects autonomous runs, and the person who chose `maximal` asked for more prompting.

## Risks / Trade-offs

- [Codex CLI marketplace installs might not run plugin hooks] → A spike on Codex 0.179.0 checks this before any build. If they do not run, the Codex path becomes the documented `install-hook` command and the edition ships for Codex desktop only.
- [Codex re-trust after each hook script update] → The readme and the setup text say to re-trust in `/hooks` after updates. The proof includes an update step.
- [Antigravity OAuth] → Antigravity registers dynamically and needs its redirect URIs accepted. A task checks the Cloud authorization server against them before release.
- [An unattended run at `maximal` gets asked for episodes it never records] → The doubling bound and the typed-turn gate cap the cost.
- [Antigravity limits] → The setup text states them: native hooks run through `cmd.exe` on Windows, which needs `python3` on the path; `PostToolUse` results need CLI v1.5.22 or later; below `maximal` the Antigravity Stop hook asks nothing, because its matcher sees no landing.

## Migration Plan

New editions only. Existing installs keep working; the getting-started text names what to remove first. Undo by removing the editions from the build and the marketplace.

## Open Questions

- The request says recall and saving worked "like before". Nothing in the code shows what changed for that user; the cause may lie in their client setup or the address move. The Session manager holds that question with the other items of the same report. Not blocking this change.
- Real-client runs need operator steps: a signed-in Codex home for proofs, a Cloud test account grant for the pre-merge run, and an Antigravity install with sign-in.
