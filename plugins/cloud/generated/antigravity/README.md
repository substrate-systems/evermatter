# Evermatter

For an Evermatter account: connects Antigravity to Evermatter and adds automatic recall and capture. It needs Antigravity CLI 1.5.22 or App 2.38 or newer.

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

1. Remove any older Evermatter entry from your MCP server settings, so Antigravity holds one connection.
2. Delete the rule file `~/.gemini/config/rules/evermatter.md`, if you made it, so the Evermatter rule does not load twice.
3. Download `evermatter-antigravity.zip` from the release `v0.255.2` at https://github.com/substrate-systems/evermatter/releases and unpack it into an empty folder named `evermatter`.
4. In the CLI, run `agy plugin install <folder>` with the path of that folder. In the App, copy the folder into `~/.gemini/config/plugins/`.
5. Run `agy plugin list` and check that `evermatter` is enabled.
6. Open the MCP server list, select `evermatter` and choose Authenticate. Check the account shown on the sign-in page before approving access.

Then chat normally. When something is worth keeping, ask Evermatter to remember it; in a new chat, ask about what you saved or where you left off.

For example:

- "Where did we leave off on this project, and what changed?"
- "What have we decided, and what evidence supports it?"
- "Review this work and preserve the conclusions that matter."

Give the assistant the information to save or name the project you mean. Evermatter can also help during ordinary work according to your chosen settings. It does not automatically import every old conversation.

## Data handling

MCP tool arguments, including user turns sent to `recall_context`, reach the authenticated Evermatter service. Reads return authorized account content; successful writes persist governed memory in that account. OAuth selects the account, and this package reaches Evermatter only through that admitted MCP connection. It does not import a local vault or share authorization between accounts. Your AI provider also processes the conversation and tool results under its policies.

## What the tools do

Most Evermatter tools only read your memory. These tools change something in your account, and each line says what that tool can change and where it can reach:

- `create_note` (Create note): changes something in your Evermatter account.
- `add_observation` (Add observation): changes something in your Evermatter account.
- `edit_note` (Edit note): changes something in your Evermatter account; can overwrite, supersede or delete saved content.
- `supersede_note` (Supersede note): changes something in your Evermatter account; can overwrite, supersede or delete saved content.
- `save_source` (Save source): changes something in your Evermatter account; can send data to or fetch data from outside your memory.
- `save_evidence` (Save evidence): changes something in your Evermatter account; can send data to or fetch data from outside your memory.
- `save_episode` (Save episode): changes something in your Evermatter account.
- `upload_files` (Upload files): changes something in your Evermatter account; can send data to or fetch data from outside your memory.
- `download_files` (Download files): changes something in your Evermatter account.
- `cancel_uploads` (Cancel waiting uploads): changes something in your Evermatter account.
- `add_record` (Add record): changes something in your Evermatter account.
- `edit_record` (Edit record): changes something in your Evermatter account; can overwrite, supersede or delete saved content.
- `add_plan_item` (Add plan item): changes something in your Evermatter account.
- `edit_plan_item` (Edit plan item): changes something in your Evermatter account; can overwrite, supersede or delete saved content.
- `decide_review_item` (Decide review item): changes something in your Evermatter account.
- `memory_settings` (Memory settings): changes something in your Evermatter account.
- `manage_memory` (Manage memory): changes something in your Evermatter account; can overwrite, supersede or delete saved content; can send data to or fetch data from outside your memory; also changes sharing, imports, exports and connections to other services.
- `transfer_memory` (Cancel or discard an import, or request an export): changes something in your Evermatter account; can overwrite, supersede or delete saved content.

## Recordings and voices

Evermatter starts no recording. It transcribes the audio that a person saves, and it names speakers only from voices that the account owner enrolls. A person who saves a recording of other people, or enrolls another person's voice, tells them first.

## Surface support

Skills and the remote MCP connector carry the portable operating contract. An always-on rule and lifecycle hooks support the Antigravity CLI and App. The rule requests native MCP activation rather than injecting a context packet.

## Release notes

Brings Evermatter's memory and knowledge skills and tools to the Antigravity CLI and App, with an always-on rule for automatic recall and hooks that check saves and ask for an episode record. Connect an existing Evermatter account through OAuth. Needs CLI 1.5.22 or App 2.38.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)

## Antigravity rule and hooks

Antigravity CLI 1.5.22 or App 2.38 sends the root conversation key that the hooks need. On an older client the hooks do nothing. For an older client, create `~/.gemini/config/rules/evermatter.md` with `trigger: always_on` in its front matter, put the text of `rules/AGENTS.md` from this archive under it, and do not install the plugin, so the rule loads once.

The always-on rule, `rules/AGENTS.md`, carries the recall instruction on every turn. It tells the assistant to read your saved involvement level from `read_instructions` before its first recall or save in a conversation, and to recall and save nothing unasked until it has the level. At `off` it recalls only when you ask. A subagent may load the rule too, and disabling the plugin removes it.

A tool-result hook reads each Evermatter tool result, a subagent's included, to learn your saved level and to see which saves landed. A Stop hook acts only in the root conversation, and only when a turn ends with no tool call while the agent is idle: a cancelled turn, an error, a call limit and a subagent's stop record nothing and ask for nothing. Both hooks keep bounded state in `~/.gemini/evermatter-hooks`, keyed on the root conversation. Hook logs contain metadata only. The commands call `python3` with a relative path, so use macOS, Linux or WSL. Evermatter's tools load eagerly, which puts their definitions into every request.

The hooks learn the involvement level of your Evermatter account when the assistant reads your instructions or settings, and keep it for a day. Until then they use `balanced`. At `maximal` the capture hook counts each turn that ends. After a few turns without an episode record it asks the assistant to save one. Each ask that you leave without a record doubles the turns needed before the next ask, and a save through an Evermatter tool resets the count. A scheduled prompt counts as a turn. At `off` the hooks ask for nothing.

## Updating

1. Run `agy plugin uninstall evermatter`.
2. Download `evermatter-antigravity.zip` from the newest release, unpack it into an empty folder named `evermatter` and install it as in the steps above. Run `agy plugin list` to check that `evermatter` is enabled.

