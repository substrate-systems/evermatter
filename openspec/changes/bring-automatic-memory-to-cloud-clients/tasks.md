## 0. Spike

- [ ] 0.1 On Codex 0.179.0, in a signed-in Codex home reserved for proofs: add a toy marketplace with `codex plugin marketplace add`, install a toy plugin with `hooks/hooks.json` (`UserPromptSubmit`, `PostToolUse`) through `codex plugin add`, trust it in `/hooks`, and record whether both hooks fire, including `PostToolUse` for an MCP call made from a code-mode cell, its `tool_name` and `tool_response` shape, how a local process can tell the plugin is enabled, the clone size and time with and without `--sparse`, and the exact upgrade commands for a release-pinned marketplace

- [x] 0.2 Antigravity CLI 1.6.2, real client: a folder install lists the skills, the rule, the server and both hooks; a plugin's MCP tools are named `mcp_<plugin>_<server>_<tool>`, so the edition keeps that prefix alone; payloads recorded for each hook, a subagent, a continuation and an interrupted turn; a result over 10 KB is cut and names a file with the whole text. Not recorded, and not relied on: a GitHub-URL install and App synchronisation (no guide documents them), `PreInvocation` for plugins (no edition uses it), and whether the core skill's description stays in context beside many other MCP servers
- [x] 0.3 Grok Build 1.0.116, real client: a pinned install turns the plugin on, and hooks wait for folder trust; `toolInput` of an MCP call wraps the arguments in `{"tool_name", "tool_input"}`; `toolResult` has the shape of the public source; a text over 20,000 bytes is cut and names a file with the whole text; tools are named `evermatter__<tool>`; `UserPromptSubmit` carries `prompt` and a bare UUID as `promptId`; a headless run ends with a second `Stop` whose reason is `shutdown`. A subagent's payload is left to 4.6

## 1. Evermatter tool-result hook

- [x] 1.1 New `PostToolUse` script (shared canonical source): Claude and Codex `tool_response`; stores a saved-preference level from the `read_instructions` `engagement` as `hook_cadence`; records successful Evermatter writes and episode records in the session state
- [x] 1.2 Capture hook reads that session state beside the transcript for its write and episode-record checks
- [x] 1.3 `install-hook` wires the new hook for Claude and Codex, and skips Codex hooks while the `codex-hooks` plugin is enabled; `_claude_hooks` and `plugins/claude-code/hooks/hooks.json` register it for the hooked Claude editions with their plugin tool-name matcher
- [x] 1.4 Writes recorded as one append-only marker per write, deleted by the Stop hook that consumes them; the prompt hook records typed-turn marks for the Stop hook
- [x] 1.5 Tests: saved level from a result; code-mode Codex payload; imitation text and printed output store nothing; default, config, env and unavailable sources leave the record; a code-mode save quiets the capture reminder

## 2. Episode ask at maximal

- [x] 2.1 At `maximal`, typed person turns (`_is_typed_text`) without a Stop-hook continuation make the ask due without a landing; unanswered asks double the needed turns up to the cap in `_EPISODE_ASK_PRESETS`; a record resets
- [x] 2.2 Tests for the new scenarios, a Codex code-mode transcript, and the unchanged `balanced` scenarios

## 3. Editions

- [x] 3.1 `codex-hooks` edition (synchronous `PostToolUse`, marketplace entry `source: local`) in `cloud_plugins.py` and `definition.json`: Cloud MCP server, skills, `hooks/hooks.json` with `--client codex --activation-mode mcp`, `PLUGIN_DATA` state, `commandWindows` (`py -3`); release notes and validation keyed by edition, `_validate_openai` on the `openai` edition only
- [x] 3.2 `.agents/plugins/marketplace.json` lists `codex-hooks`; the generated readme pins `--ref v<release>` with `--sparse`; the distribution guide uses `<version>`; setup text names the upgrade commands
- [x] 3.3 Getting-started text: remove an existing Evermatter MCP entry, directory edition or local hooks first; re-trust hooks after updates
- [x] 3.4 `openai` readme keeps its "without lifecycle hooks" text and says what Codex then lacks; the link to `codex-hooks` waits for task 4.1
- [x] 3.5 `docs/cloud-plugin-distribution.md` describes the `codex-hooks` edition and its setup; README and `docs/ai-assistant-guide.md` name the Antigravity and Grok Build editions only; replace the `claude-hooks` readme line about `EVERMATTER_PROMINENCE=maximal`
- [x] 3.6 `cloud-plugin.py build` and `check` pass; generated trees committed

- [x] 3.7 `antigravity` edition per design: `plugin.json`, `mcp_config.json`, skills, the always-on rule generated from the hook script's level-neutral activation text, getting-started text that removes the earlier `~/.gemini/config/rules/evermatter.md` rule file first, `hooks.json` (`PostToolUse` in every conversation under the root key, `Stop` in the root only), `--client antigravity` state home, release archive; tests for each spec scenario. Built, with tests on payloads from the documentation. Open until spike 0.2 has recorded payloads and the tests run on them
- [x] 3.8 `grok` edition per design: `--client grok` camelCase input adapter, `GROK_PLUGIN_DATA`, `evermatter__.*` matcher, `Stop` only on `end_turn` with `stopHookActive` false, typed-turn mark from `UserPromptSubmit`. Tests use the shapes that spike 0.3 recorded
- [x] 3.9 Listing disclosures: tool lines generated from the command surface's hints, the recordings and voice-enrolment paragraph in `plugins/cloud/definition.json`, the media skill sentence; regenerate. Replace the instruction-only Antigravity text from task 3.5 (README "Evermatter ships no Antigravity hooks yet", the guide and the distribution doc) with the docs requirement's Antigravity and Grok sections

## 4. Proof on real clients

- [ ] 4.1 Before any setup text announces the edition, on a Codex subscription and not on an API key: fresh Codex 0.179.0 sessions, installed only from the unmodified `codex-hooks` edition through a branch-pinned marketplace, signed in to a Cloud test account. Cases at `maximal` and silent: recall on a work question; a governed save or `save_episode` without a landing; no recall on chit-chat; a Japanese turn; a short follow-up; a turn with heavy tool output before the next prompt; a migration case starting from a manual MCP entry at the legacy Cloud address; an update that needs a re-trust. Paired with the same cases without the plugin's hooks. Report pass^3 on the claimed cases, and check that the stored level file and the fired ask exist. Then add the Codex setup steps to README and `docs/ai-assistant-guide.md`, the link in the `openai` readme and the user note
- [x] 4.2 Before merge: one Claude Code session with the `claude-hooks` edition at `maximal` shows the level from the tool-result hook. Evidence, Claude Code 2.1.354: `tool_response` is a JSON string, the hook stored `maximal` with the source `preference:context`, and the Stop hook asked for a save. Limit: the server was a local one, so the Cloud sign-in is not covered

- [x] 4.3 Before merge: the Antigravity CLI, installed only from the generated edition, with a local server in a throwaway memory in place of Cloud: pass^3 on recall on a work question and the episode ask at `maximal`, where each run starts without a stored level and also checks that the level file then holds the saved level and that the Stop hook fired the ask; one run each at `off` and `light`, for a subagent's save (counts for the root), an interrupted turn (no count, no ask) and a Stop continuation (no second ask)
- [x] 4.4 Before any setup text or user note announces the edition, and before it is submitted: Grok Build, installed only from the edition, with a server in a throwaway memory: one real conversation at `maximal` that recalls on a work question with only the skill and server instructions, saves a decision that nobody asked it to save, and in which the stored level file holds the saved level and the Stop hook fires the ask. A failure is fixed and the conversation repeated before the submission
- [ ] 4.5 Before Antigravity and Grok Build are submitted: each edition unmodified, signed in to an Evermatter Cloud account: the sign-in, one save and its recall, the context in which the gateway places the client, and the stored level
- [ ] 4.6 Before Grok Build is submitted: record the payloads of a turn in which a subagent runs, and check that a save by the subagent counts for the turn and that its own end asks for nothing

## 5. Corrections after the blind review of 2026-12-22

- [x] 5.1 Grok Build results: read the serialised `ToolOutput` MCP type; an error, a cut payload or a refusal leaves no mark and teaches no level; test payloads mirror the source's named types
- [x] 5.2 Unknown level: `--account-level` on every hooked edition except the packaged self-hosted archive; the neutral text and no ask with no stored level or an expired one
- [x] 5.3 The saved coding level from a connection in the `conversation` context, and from a `memory_settings` change
- [x] 5.4 Tests in `tests/test_hook_tool_result.py` for 5.2 and 5.3: `off`, `light` and no level, fresh and expired, for Codex and Claude; a local install without the flag; settings replies from the server's own commands
- [x] 5.5 Typed turns from Antigravity's `lastUserInput` and Grok Build's `UserPromptSubmit`; machine envelopes and prompts that the client starts itself never count
- [x] 5.6 The limits below `maximal` stated in the readmes, release notes, guides and specs; the Grok Build step for local Claude Code hooks; no `.grok-plugin/marketplace.json`
- [x] 5.7 Listing lines say what each tool does, from the server's own descriptions
- [x] 5.8 A level that the server reports counts although nobody saved it: with `--account-level` the hooks store `default`, `config` and `env` for a day, and the coding default for a connection in the `conversation` context; a reply about an unreadable saved record stores nothing, also when its source is `config`
- [x] 5.9 "Client hooks resolve their level from the stored saved level" limits the machine's configuration to installs for a local vault; the served `hook_cadence` statement, its requirement and the engagement skill reference do the same
- [x] 5.10 The change to the two existing Claude editions stated in the proposal, the migration plan and their readmes
- [x] 5.11 One folder rule in the hook script, which the installer imports: group write by the owner's private group is accepted; the limit and the `chmod` remedy in the distribution guide
- [x] 5.12 A test that runs the generated `claude-hooks` tool-result hook under a 0775 folder: a private group stores the level; a shared group or 0777 stores nothing
- [x] 5.13 Installs whose state folder the hooks refuse: named in the proposal, the migration plan and the readmes of the two existing Claude editions; the symlink case with its own remedy in the distribution guide; one requirement for the folders that the hooks accept
- [x] 5.14 Antigravity's 24,000-byte limit for a preloaded skill body: the build moves whole sections of the core skill into its references for that edition only, and refuses a longer body
- [x] 5.15 A level tool's reply that the client cut is read from the file it names, inside the conversation's own folder only; Grok Build's argument wrapper is opened, so a changed level is learned, a preview is no save and a save behind an operation is one

## 6. Delivery

- [ ] 6.1 One blind review, merge, release
- [ ] 6.2 Strict OpenSpec gate before and after archive; archive when shipped
