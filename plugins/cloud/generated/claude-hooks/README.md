# Evermatter

For an Evermatter account: connects Claude to Evermatter and adds automatic recall and capture.

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

In Claude Code, run `/plugin marketplace add substrate-systems/evermatter-plugins`, then `/plugin install evermatter@evermatter`, then sign in through `/mcp`. In Claude and Cowork, upload this file as a plugin, open the plugin's Connectors tab, connect Evermatter and sign in to your Evermatter account. If you installed Evermatter from the Claude directory, added it as a connector or use the local Evermatter plugin, remove that first, so Claude does not hold two connections or run each hook twice. Then chat normally. When something is worth keeping, ask Evermatter to remember it; in a new chat, ask about what you saved or where you left off.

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

Skills and the remote MCP connector carry the portable operating contract. Trusted lifecycle hooks support Claude Code and Cowork; they do not run in Claude Chat. Hooks request native MCP activation rather than injecting a context packet.

## Release notes

Updates the Evermatter icon and memory workflow guidance. Trusted lifecycle hooks support activation, governed capture and local continuation on supported Claude Code and Cowork installations. Claude Chat uses the MCP connection and skills without command hooks.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)

## Claude lifecycle hooks

To install this plugin in Claude Code, run `/plugin marketplace add substrate-systems/evermatter-plugins`, then `/plugin install evermatter@evermatter`. On supported Cowork/Claude Code surfaces, trust the plugin's command hooks through the normal client approval flow. They invoke canonical Python scripts directly and require a real `python3` executable on the execution host; Python dependencies are not installed by this package. Hooks use only the admitted MCP connection. Retrieval requests context activation; capture asks the assistant to preserve governed outcomes. Neither bypasses the live server's write policy. A tool-result hook reads each Evermatter tool result to learn your saved involvement level and to see which saves landed. Local hooks inspect the client transcript and workspace metadata for cadence and structural continuation, keeping bounded state in `CLAUDE_PLUGIN_DATA`, not inside the versioned package. Hook logs contain metadata only, not prompt or assistant snippets. Hooks do not execute in Claude Chat. The hooks learn the involvement level of your Evermatter account when the assistant reads your instructions or settings, and keep it for a day. Until then they use `balanced`. At `balanced` the capture check runs after a turn that lands work (a commit, push, merge, pull request or a file handed over). At `maximal` it runs after each substantial reply, within a short per-session cooldown, and a few typed turns are enough to ask for an episode record even when nothing landed.
