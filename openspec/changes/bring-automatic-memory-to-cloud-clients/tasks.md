## 0. Spike

- [ ] 0.1 On Codex 0.179.0, in a signed-in Codex home reserved for proofs: add a toy marketplace with `codex plugin marketplace add`, install a toy plugin with `hooks/hooks.json` (`UserPromptSubmit`, `PostToolUse`) through `codex plugin add`, trust it in `/hooks`, and record whether both hooks fire, including `PostToolUse` for an MCP call made from a code-mode cell and its `tool_response` shape

## 1. Evermatter tool-result hook

- [ ] 1.1 New `PostToolUse` script (shared canonical source): Claude and Codex `tool_response`, Antigravity native `result`; stores a saved-preference level from `read_instructions` or `memory_settings` `engagement` as `hook_cadence`; records successful Evermatter writes and episode records in the session state
- [ ] 1.2 Capture hook reads that session state beside the transcript for its write and episode-record checks
- [ ] 1.3 `install-hook` wires the new hook for Claude and Codex, and skips Codex hooks while the `codex-hooks` plugin is enabled
- [ ] 1.4 Tests: saved level from a result; code-mode Codex payload; imitation text and printed output store nothing; default, config, env and unavailable sources leave the record; a code-mode save quiets the capture reminder

## 2. Episode ask at maximal

- [ ] 2.1 At `maximal`, typed person turns (`_is_typed_text`) without a Stop-hook continuation make the ask due without a landing; unanswered asks double the needed turns up to the cap in `_EPISODE_ASK_PRESETS`; a record resets
- [ ] 2.2 Tests for the new scenarios, a Codex code-mode transcript, and the unchanged `balanced` scenarios

## 3. Editions

- [ ] 3.1 `codex-hooks` edition in `cloud_plugins.py` and `definition.json`: Cloud MCP server, skills, `hooks/hooks.json` with `--client codex --activation-mode mcp`, `PLUGIN_DATA` state, `commandWindows` (`py -3`); release notes and validation keyed by edition, `_validate_openai` on the `openai` edition only
- [ ] 3.2 `antigravity` edition: `plugin.json`, `mcp_config.json`, skills, native `hooks.json` with `PreInvocation` (once per new `lastUserInput` per `conversationId`), `PostToolUse` (`call_mcp_tool|mcp_.*`) and `Stop` (episode ask from session state); Antigravity envelope adapter in the hook scripts
- [ ] 3.3 List both editions in the release-synced `substrate-systems/evermatter-plugins` marketplace through the release sync that lists the hooked Claude edition
- [ ] 3.4 Getting-started text: remove an existing Evermatter MCP entry, directory edition or local hooks first; re-trust hooks after updates
- [ ] 3.5 `openai` readme links the `codex-hooks` edition and keeps its "without lifecycle hooks" text
- [ ] 3.6 README, `docs/ai-assistant-guide.md`, `docs/cloud-plugin-distribution.md`: Codex and Antigravity Cloud setup through the editions, the `install-hook --client codex --activation-mode mcp` fallback, the standing-instruction fallback, the current Cloud address; replace the `claude-hooks` readme line about `EVERMATTER_PROMINENCE=maximal`
- [ ] 3.7 Check that the Cloud authorization server accepts Antigravity's documented OAuth redirect URIs
- [ ] 3.8 `cloud-plugin.py build` and `check` pass; generated trees committed

## 4. Proof on real clients

- [ ] 4.1 Before merge, with the operator's grant for a Cloud test account: fresh Codex 0.179.0 sessions on the laptop, installed only from the unmodified `codex-hooks` edition through a branch-pinned marketplace, signed in to Cloud. Cases at `maximal` and silent: recall on a work question; a governed save or `save_episode` without a landing; no recall on chit-chat; a Japanese turn; a short follow-up; a turn with heavy tool output before the next prompt; a migration case starting from a manual Cloud MCP entry; an update that needs a re-trust. Paired with the same cases without the plugin's hooks. Report pass^3 on the claimed cases and record the run in the eval-runs collection
- [ ] 4.2 Antigravity: the edition's hook commands run against the documented native payloads; then, with the operator's Antigravity install and sign-in, one real CLI session that recalls on a work question and is asked for an episode at `maximal`

## 5. Delivery

- [ ] 5.1 One blind review, merge, release
- [ ] 5.2 Strict OpenSpec gate before and after archive; archive when shipped
