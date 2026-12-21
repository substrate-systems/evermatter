## Context

Facts this design rests on:

- **Shared hook scripts.** The hook scripts live in `plugins/claude-code/hooks/` and serve Claude and Codex through `--client`.
- **MCP activation mode.** In this mode (`--activation-mode mcp`) the prompt hook sends no user text. It injects an activation text that tells the agent to call `recall_context` through its own MCP connection.
  - A run in a throwaway `CODEX_HOME`, with no vault, no service and no credential, emitted that text.
  - The log line was `lane=mcp hits=0 session=none`.
- **How the level reaches the hooks.** The stored level comes only from the prompt hook's REST session fetch, through the `hook_cadence` block (`agent-prominence-control`).
  - The Cloud archives ship without `evermatter_local_credentials.py`, so no REST lane exists there.
  - `_prominence()` in the capture hook then reads the environment and the config file, then falls back to `balanced`.
- **What the agent already sees.** `read_instructions` (bootstrap) returns `engagement` with `level` and `source` (`preference:context`, `preference`, `env`, `config`, `default`, `preference:unavailable`). The agent receives this reply through its own MCP connection, so it lands in the client transcript.
- **The landing rule.** The episode ask needs a landing at every level (`agent-bootstrap-contract`, "The client episode ask needs a landing since the last ask or record", introduced in #1537). The reason: an autonomous run that never records would otherwise be blocked at every cooldown.
- **OpenAI directory submission.** It refuses any hook declaration (`_validate_openai` in `cloud_plugins.py`), so the `openai` edition cannot carry hooks.
- **Codex.** Codex supports `UserPromptSubmit`, `Stop`, `SessionStart` and `PreCompact` hooks, on by default in current releases. Each hook definition is trusted once through `/hooks`. Plugins can bundle hooks: by default `hooks/hooks.json` in the plugin root, or a `hooks` field in `.codex-plugin/plugin.json`. Codex sets `PLUGIN_ROOT`, `PLUGIN_DATA`, `CLAUDE_PLUGIN_ROOT` and `CLAUDE_PLUGIN_DATA` for plugin hooks. The hook payloads carry `session_id`, `transcript_path` and `turn_id`; Stop adds `stop_hook_active` and `last_assistant_message`. A marketplace is `.agents/plugins/marketplace.json` in a repository, added with `codex plugin marketplace add owner/repo`. The build guide says lifecycle hooks apply to plugins installed manually in Codex desktop and that plugins with hooks cannot enter the public directory; whether a CLI marketplace install runs them is not stated.
- **Antigravity.**
  - Its native `hooks.json` has `SessionStart`, `PreToolUse`, `PostToolUse`, `PreInvocation`, `PostInvocation` and `Stop`.
  - `SessionStart`, `PreInvocation` and `PostInvocation` inject text through `injectSteps`.
  - `Stop` can continue with a `reason`, which Antigravity injects as a system message.
  - The portable Agent Plugins 1.1.0 format adds `UserPromptSubmit` (App v2.39.0+).
  - Always-on rules (`AGENTS.md` or `GEMINI.md`, and `rules/*.md` with `trigger: always_on`) load on every turn. That includes a plugin's own `rules/AGENTS.md`.
  - An Agent Plugin is a folder with `plugin.json`, `hooks.json`, `mcp_config.json` and `rules/`. The plugins page lists `SessionStart`, `Stop`, `PreToolUse` and `PostToolUse` for plugin hooks. Users install a plugin from the official marketplace, from a local folder (`agy plugin install <path>`) or by placing it in `~/.gemini/config/plugins/`; no Git URL install is documented.
  - A hosted HTTPS MCP server in a plugin signs in through OAuth when the provider supports Dynamic Client Registration. Evermatter Cloud's authorization server publishes a `registration_endpoint` and `client_id_metadata_document_supported: true`.

## Goals / Non-Goals

**Goals:**
- A Cloud user of Codex or Antigravity gets automatic recall and capture checks from one install.
- The hooks run at the level the person saved.
- At `maximal`, a person-driven session is asked for an episode without committing code.

**Non-Goals:**
- The hooks never write memory themselves; the agent authors every save.
- No change to the ChatGPT directory edition beyond its pointer text.
- No hook for Antigravity's IDE beyond what its documented hook files support.

## Decisions

### D1. How a Cloud hook learns the saved level

Chosen: **read the level from the agent's own `read_instructions` reply in the client transcript.**
- The prompt hook already asks the agent to call `read_instructions` when it lacks the current rules.
- The hook scans the transcript backwards, under a byte bound, for the newest Evermatter tool result whose `engagement` names a level with a saved-preference source.
- The hook stores that level through the same `hook_cadence` record, with the same one-day expiry and the same rule that only a saved preference supplies a level.
- With no such result, today's resolution holds: environment, then config, then default.

Alternatives:
- **Hook-owned Cloud credential**, a second OAuth sign-in for the hook. Rejected: it adds a credential on disk and a second consent flow, for a value the agent already receives.
- **Server-side cadence**, where the server's recall replies ask for an episode when one is due. This would also reach hookless clients. Rejected for this change: the server cannot see turns that make no call. Deferred as a follow-up for hookless clients.

Risk: a page the agent reads could contain text that looks like an `engagement` block. The hook therefore accepts a block only from a tool result whose tool name belongs to the Evermatter server, and never from user or assistant text. A forged level changes only how often a reminder fires, never what is saved.

### D2. Packaging

Chosen: two new editions built from `plugins/cloud/definition.json`.

- **`codex-hooks`**
  - A Codex plugin with the Cloud MCP server, the skills and `hooks/hooks.json`.
  - The hook commands run the canonical scripts with `--client codex --activation-mode mcp`, with state under `CLAUDE_PLUGIN_DATA`.
  - It is listed in the repository's Codex marketplace.
- **`antigravity`**
  - An Agent Plugin folder with the Cloud MCP server (`mcp_config.json`), the skills, `hooks.json` and an always-on `rules/AGENTS.md`. It ships as a release asset that the user unpacks into `~/.gemini/config/plugins/` or installs with `agy plugin install <path>`.
  - The always-on rule carries the per-turn activation contract: the same text the Codex prompt hook injects. A rule loads on every turn on every Antigravity surface, so no per-prompt hook is needed.
  - `SessionStart` asks for `read_instructions` once. `Stop` carries the capture check and the episode ask, through the same scripts with an Antigravity envelope adapter.
  - Rejected: per-prompt injection through native `PreInvocation`. It fires per model call, injected steps persist in history, and the plugins page does not list it for plugin hooks.

The `openai` directory edition keeps no hooks. Its readme names the `codex-hooks` edition for Codex users. This matches how the Claude directory edition names the hooked edition.

Alternative: `uvx evermatter@<release> install-hook --cloud`. Rejected as the primary path: it needs a Python package install for a Cloud user. It stays documented for Codex users who do not use plugins.

### D3. Episode ask at `maximal`

Chosen: at `maximal`, the episode ask counts substantive turns as well as landings.
- A substantive turn is one the existing gate already counts: a reply at or over the length threshold, not continued by a Stop hook (`stop_hook_active` false).
- A hook cannot tell a person's prompt from a harness's, so the bound on repeated asks carries the protection that the landing rule gave autonomous runs. An ask answered without a record doubles the substantive turns needed before the next ask, up to a cap of 24 turns. A successful record resets the count to K.
- Below `maximal`, the landing rule is unchanged.

Why only `maximal`: the landing rule protects autonomous runs from repeated blocks, and the person who chose `maximal` asked for more prompting.

## Risks / Trade-offs

- [Codex marketplace plugins might not run bundled hooks in some versions] → The proof runs the shipped install on Codex 0.179.0. The documented `install-hook` path stays as a fallback.
- [Antigravity plugin hooks may differ by surface] → The always-on rule carries the per-turn contract on every surface; the hooks add only the session-start ask and the Stop checks.
- [An unattended run at `maximal` gets asked for episodes it never records] → The doubling bound in D3 caps the cost at a few extra turns per run.
- [Transcript scan cost] → The scan reads at most a fixed tail of the transcript, on the prompt hook only.

## Migration Plan

New editions only. Existing installs keep working. Undo by removing the editions from the build and the marketplace.

## Open Questions

None blocking. The real-client Antigravity run needs an Antigravity install with the operator's sign-in.
