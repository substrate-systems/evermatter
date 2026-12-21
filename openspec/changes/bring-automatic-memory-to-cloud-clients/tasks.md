## 1. Level without a REST lane

- [ ] 1.1 Prompt hook reads the newest Evermatter `read_instructions` engagement block from the transcript tail (Claude and Codex formats) when no REST lane exists, and stores it as `hook_cadence` under the saved-preference rule
- [ ] 1.2 Tests: a Cloud hook resolves `maximal` from a bootstrap reply; imitation text in user or assistant content stores nothing; a default source stores a no-level record

## 2. Episode ask at maximal

- [ ] 2.1 Capture hook: at `maximal`, substantive turns make the ask due without a landing; unanswered asks double the needed turns up to 24; a record resets to K
- [ ] 2.2 Tests for the two new scenarios and the unchanged `balanced` scenarios

## 3. Editions

- [ ] 3.1 `codex-hooks` edition in `cloud_plugins.py` and `definition.json`: Cloud MCP server, skills, `hooks/hooks.json` with `--client codex --activation-mode mcp`, state under the plugin data directory; listed in `.agents/plugins/marketplace.json`
- [ ] 3.2 `antigravity` edition: `plugin.json`, `mcp_config.json`, skills, `rules/AGENTS.md` with the activation contract from its one source, `hooks.json` with `SessionStart` and `Stop`; Antigravity envelope adapter in the hook scripts; release archive
- [ ] 3.3 `openai` directory readme names the `codex-hooks` edition
- [ ] 3.4 README and `docs/ai-assistant-guide.md`: Codex and Antigravity Cloud setup through the editions; standing-instruction fallback; current Cloud address
- [ ] 3.5 `cloud-plugin.py build` and `check` pass; the generated trees are committed

## 4. Proof on real clients

- [ ] 4.1 Fresh Codex 0.179.0 sessions on the laptop, installed only from the shipped `codex-hooks` edition, against a local server on the Cloud tool surface with no REST credential and a disposable vault: at `maximal` and silent, recall on a work question, a governed save or `save_episode` after substantive turns without a landing, no recall on chit-chat; a Japanese turn and a short follow-up; paired with a run without the edition's hooks
- [ ] 4.2 Antigravity edition files checked against the documented hook payloads and rule loading by a scripted run of the hook commands
- [ ] 4.3 After release, with the operator's grant: the same Codex run against the operator's canary Cloud cell

## 5. Delivery

- [ ] 5.1 One blind review, merge, release
- [ ] 5.2 Strict OpenSpec gate before and after archive; archive when shipped
