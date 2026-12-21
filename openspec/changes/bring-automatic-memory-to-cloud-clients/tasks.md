## 0. Spike

- [ ] 0.1 On Codex 0.179.0, in a signed-in Codex home reserved for proofs: add a toy marketplace with `codex plugin marketplace add`, install a toy plugin with `hooks/hooks.json` (`UserPromptSubmit`, `PostToolUse`) through `codex plugin add`, trust it in `/hooks`, and record whether both hooks fire, including `PostToolUse` for an MCP call made from a code-mode cell, its `tool_name` and `tool_response` shape, how a local process can tell the plugin is enabled, the clone size and time with and without `--sparse`, and the exact upgrade commands for a release-pinned marketplace

## 1. Evermatter tool-result hook

- [ ] 1.1 New `PostToolUse` script (shared canonical source): Claude and Codex `tool_response`; stores a saved-preference level from `read_instructions` or `memory_settings` `engagement` as `hook_cadence`; records successful Evermatter writes and episode records in the session state
- [ ] 1.2 Capture hook reads that session state beside the transcript for its write and episode-record checks
- [ ] 1.3 `install-hook` wires the new hook for Claude and Codex, and skips Codex hooks while the `codex-hooks` plugin is enabled; `_claude_hooks` and `plugins/claude-code/hooks/hooks.json` register it for the hooked Claude editions with their plugin tool-name matcher
- [ ] 1.4 Writes recorded as one append-only marker per write, deleted by the Stop hook that consumes them; the prompt hook records typed-turn marks for the Stop hook
- [ ] 1.5 Tests: saved level from a result; code-mode Codex payload; imitation text and printed output store nothing; default, config, env and unavailable sources leave the record; a code-mode save quiets the capture reminder

## 2. Episode ask at maximal

- [ ] 2.1 At `maximal`, typed person turns (`_is_typed_text`) without a Stop-hook continuation make the ask due without a landing; unanswered asks double the needed turns up to the cap in `_EPISODE_ASK_PRESETS`; a record resets
- [ ] 2.2 Tests for the new scenarios, a Codex code-mode transcript, and the unchanged `balanced` scenarios

## 3. Editions

- [ ] 3.1 `codex-hooks` edition (synchronous `PostToolUse`, marketplace entry `source: local`) in `cloud_plugins.py` and `definition.json`: Cloud MCP server, skills, `hooks/hooks.json` with `--client codex --activation-mode mcp`, `PLUGIN_DATA` state, `commandWindows` (`py -3`); release notes and validation keyed by edition, `_validate_openai` on the `openai` edition only
- [ ] 3.2 `.agents/plugins/marketplace.json` lists `codex-hooks`; the generated readme pins `--ref v<release>` with `--sparse`; README and guides use `<version>`; setup text names the upgrade commands
- [ ] 3.3 Getting-started text: remove an existing Evermatter MCP entry, directory edition or local hooks first; re-trust hooks after updates
- [ ] 3.4 `openai` readme links the `codex-hooks` edition and keeps its "without lifecycle hooks" text
- [ ] 3.5 README, `docs/ai-assistant-guide.md`, `docs/cloud-plugin-distribution.md`: Codex Cloud setup through the `codex-hooks` edition; Antigravity instruction setup (current address, replace an older entry, the block as `~/.gemini/config/rules/evermatter.md` with `trigger: always_on`, the outcome limit, sign-in unverified); the `install-hook --client codex --activation-mode mcp` fallback, the standing-instruction fallback, the current Cloud address; replace the `claude-hooks` readme line about `EVERMATTER_PROMINENCE=maximal`
- [ ] 3.6 `cloud-plugin.py build` and `check` pass; generated trees committed

## 4. Proof on real clients

- [ ] 4.1 Before merge, with the operator's grant for a Cloud test account: fresh Codex 0.179.0 sessions on the laptop, installed only from the unmodified `codex-hooks` edition through a branch-pinned marketplace, signed in to Cloud. Cases at `maximal` and silent: recall on a work question; a governed save or `save_episode` without a landing; no recall on chit-chat; a Japanese turn; a short follow-up; a turn with heavy tool output before the next prompt; a migration case starting from a manual MCP entry at the legacy Cloud address; an update that needs a re-trust. Paired with the same cases without the plugin's hooks. Report pass^3 on the claimed cases and record the run in the eval-runs collection
- [ ] 4.2 One Claude Code session with the `claude-hooks` edition at `maximal` shows the level from the tool-result hook

## 5. Follow-up

- [ ] 5.1 Open the Antigravity hooks change, whose first task is a real Antigravity CLI spike (turn boundary, subagents, cancel, Stop timing, sign-in), once the operator has installed Antigravity and signed in

## 6. Delivery

- [ ] 6.1 One blind review, merge, release
- [ ] 6.2 Strict OpenSpec gate before and after archive; archive when shipped
