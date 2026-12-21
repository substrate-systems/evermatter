# Evermatter

For an Evermatter account: connects Codex to Evermatter and adds automatic recall and capture.

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

1. Remove any Evermatter MCP server entry from your Codex `config.toml`.
2. Remove the Evermatter plugin from the OpenAI directory, if you installed it, so Codex holds one connection.
3. If you ran `install-hook --client codex`, run `uvx evermatter@0.255.1 install-hook --client codex --uninstall`.
4. Run `codex plugin marketplace add substrate-systems/evermatter --ref v0.255.1 --sparse .agents/plugins --sparse plugins/cloud/generated/codex-hooks`.
5. Run `codex plugin add evermatter@evermatter`.
6. Start Codex, open `/hooks` and trust the Evermatter hooks.
7. Sign in to your Evermatter account when Codex asks. Check the account shown on the sign-in page before approving access.

Then chat normally. When something is worth keeping, ask Evermatter to remember it; in a new chat, ask about what you saved or where you left off.

For example:

- "Where did we leave off on this project, and what changed?"
- "What have we decided, and what evidence supports it?"
- "Review this work and preserve the conclusions that matter."

Give the assistant the information to save or name the project you mean. Evermatter can also help during ordinary work according to your chosen settings. It does not automatically import every old conversation.

## Data handling

MCP tool arguments, including user turns sent to `recall_context`, reach the authenticated Evermatter service. Reads return authorized account content; successful writes persist governed memory in that account. OAuth selects the account, and this package reaches Evermatter only through that admitted MCP connection. It does not import a local vault or share authorization between accounts. Your AI provider also processes the conversation and tool results under its policies.

## Surface support

Skills and the remote MCP connector carry the portable operating contract. Trusted lifecycle hooks support Codex. Hooks request native MCP activation rather than injecting a context packet.

## Release notes

Brings Evermatter's memory and knowledge skills and tools to Codex, with trusted lifecycle hooks for automatic recall, governed capture and local continuation. Connect an existing Evermatter account through OAuth. Trust the hooks in `/hooks` after each install or update.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)

## Codex lifecycle hooks

Codex asks you to trust each hook in `/hooks` the first time, and again after every update. The hooks invoke canonical Python scripts directly and require a real `python3` executable (`py -3` on Windows) on the execution host; Python dependencies are not installed by this package. Hooks use only the admitted MCP connection. Retrieval requests context activation; capture asks the assistant to preserve governed outcomes. Neither bypasses the live server's write policy. A tool-result hook reads each Evermatter tool result to learn your saved involvement level and to see which saves landed, including saves made from a code-mode script. Local hooks inspect the client transcript and workspace metadata for cadence and structural continuation, keeping bounded state in `PLUGIN_DATA`, not inside the versioned package. Hook logs contain metadata only, not prompt or assistant snippets.

The hooks learn the involvement level of your Evermatter account when the assistant reads your instructions or settings, and keep it for a day. Until then they use `balanced`. At `balanced` the capture check runs after a turn that lands work (a commit, push, merge, pull request or a file handed over). At `maximal` it runs after each substantial reply, within a short per-session cooldown, and a few typed turns are enough to ask for an episode record even when nothing landed.

## Updating

1. Run `codex plugin marketplace remove evermatter`.
2. Repeat the `marketplace add` and `plugin add` steps above with the newest release tag.
3. Open `/hooks` and trust the hooks again, because Codex asks for trust after every update.

