# Evermatter

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

Install the plugin and connect your Evermatter account. Check the account shown on the sign-in page before approving access. Then chat normally. When something is worth keeping, ask Evermatter to remember it; in a new chat, ask about what you saved or where you left off.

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

Skills and the remote MCP connector carry the portable operating contract. This public directory package contains skills and a remote MCP connection, without lifecycle hooks.

Lifecycle hooks are available in the full Evermatter plugin. They add automatic recall, capture checks and continuation on Claude Code and Cowork. To use it in Claude Code, run `/plugin marketplace add substrate-systems/evermatter-plugins`, then `/plugin install evermatter@evermatter` instead of installing this edition.

## Release notes

Ships skills and the remote MCP connection for Claude Chat, Cowork and Claude Code, without command hooks or local scripts. Connect an existing Evermatter account through OAuth. The full Evermatter plugin adds lifecycle hooks.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)
