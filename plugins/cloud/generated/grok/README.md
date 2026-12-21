# Evermatter

For an Evermatter account: connects Grok Build to Evermatter and adds automatic capture checks.

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

1. Remove any older Evermatter entry from your Grok Build MCP settings, so Grok Build holds one connection.
2. Run `grok plugin install substrate-systems/evermatter@v0.255.1#plugins/cloud/generated/grok --trust`.
3. Enable the plugin. Grok Build leaves a new plugin off until you enable it in `/plugins`.
4. Sign in to your Evermatter account when Grok Build asks. Check the account shown on the sign-in page before approving access.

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

Skills and the remote MCP connector carry the portable operating contract. Lifecycle hooks support Grok Build. They check saves; recall rests on the skill and the server's instructions, because no Grok Build hook can add text before a turn.

## Release notes

Brings Evermatter's memory and knowledge skills and tools to Grok Build, with hooks that check saves and ask for an episode record. Recall rests on the skill and the server's instructions. Connect an existing Evermatter account through OAuth.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)

## Grok Build hooks

Recall rests on the Evermatter skill and the server's instructions, because no Grok Build hook can add text before a turn. The hooks check saves. A tool-result hook reads each Evermatter tool result to learn your saved level and to see which saves landed. A Stop hook acts only when a turn ends normally and no earlier stop hook is running it again. Both hooks keep bounded state in `GROK_PLUGIN_DATA`, not inside the versioned package. Hook logs contain metadata only. The commands run through a shell with `python3`, so use macOS, Linux or WSL. Grok Bot and bots built on the xAI API do not load plugins; they reach Evermatter through its MCP connection and its instructions only.

The hooks learn the involvement level of your Evermatter account when the assistant reads your instructions or settings, and keep it for a day. Until then they use `balanced`. At `maximal` the capture hook counts each turn that ends. After a few turns without an episode record it asks the assistant to save one. Each ask that you leave without a record doubles the turns needed before the next ask, and a save through an Evermatter tool resets the count. A scheduled prompt counts as a turn. At `off` the hooks ask for nothing.

## Updating

1. Run `grok plugin install substrate-systems/evermatter@v0.255.1#plugins/cloud/generated/grok --trust`, or with the tag of a newer release if one exists.
2. Check in `/plugins` that the plugin is still enabled.

