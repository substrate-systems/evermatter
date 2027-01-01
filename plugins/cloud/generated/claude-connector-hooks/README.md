# Evermatter (self-hosted)

For your own Evermatter server, already connected to Claude as a connector: adds Evermatter's skills and automatic recall and capture to that connection.

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

Connect Evermatter to your assistant first, as a connector or a custom MCP server for your Evermatter account or your own Evermatter server. This edition adds lifecycle hooks and skills and bundles no MCP server, so it uses the Evermatter connection your account already has. Name that connection Evermatter: the hooks take your involvement level only from a connection with that name, so a second one for another account does not change it. Install the Evermatter plugin instead if you have not connected Evermatter. Then chat normally. When something is worth keeping, ask Evermatter to remember it; in a new chat, ask about what you saved or where you left off.

For example:

- "Where did we leave off on this project, and what changed?"
- "What have we decided, and what evidence supports it?"
- "Review this work and preserve the conclusions that matter."

Give the assistant the information to save or name the project you mean. Evermatter can also help during ordinary work according to your chosen settings. It does not automatically import every old conversation.

## Data handling

MCP tool arguments, including user turns sent to `recall_context`, reach the authenticated Evermatter service. Reads return authorized account content; successful writes persist governed memory in that account. The connection you added selects the account. This package reaches Evermatter through that admitted MCP connection and, for a file that is saved, through an upload that the connection opens. It does not import a local vault or share authorization between accounts. Your AI provider also processes the conversation and tool results under its policies.

## What the tools do

Most Evermatter tools only read your memory. These tools change something in your account. Each line says what the tool does and where it can reach:

- `create_note` (Create note): Save a conclusion as a note, or a method assistants should follow as type skill.
- `add_observation` (Add observation): Add one line (an observation) to an existing note.
- `edit_note` (Edit note): Change a note with one action; can overwrite, supersede or delete content.
- `supersede_note` (Supersede note): Replace a changed conclusion, keeping the old note linked and readable; can overwrite, supersede or delete content.
- `save_source` (Save source): Keep original material unchanged; while silent saving is on, also keep each file that you show, without being asked; can send data to or fetch data from outside your memory.
- `save_evidence` (Save evidence): Keep proof as append-only evidence in the turn it arrives: text with a name, files, or upload={path}; can send data to or fetch data from outside your memory.
- `save_episode` (Save episode): Save a recap of this session: what was worked on, decided, left open or said.
- `upload_files` (Upload files): Send files, or an archive to import, into your memory; can send data to or fetch data from outside your memory.
- `download_files` (Download files): Get the original files of pages back out of memory.
- `cancel_uploads` (Cancel waiting uploads): Delete waiting files you sent in this session, or end an unused upload and its link; can overwrite, supersede or delete content.
- `add_record` (Add record): Add a row to a Records collection: something that happened or is tracked, such as a purchase.
- `edit_record` (Edit record): Change fields of one Records row; can overwrite, supersede or delete content.
- `add_plan_item` (Add plan item): Add to a plan.
- `edit_plan_item` (Edit plan item): Edit a plan item; can overwrite, supersede or delete content.
- `decide_review_item` (Decide review item): Decide a review item.
- `memory_settings` (Memory settings): See and change how Evermatter works for the person, and what it is doing for them now; can overwrite, supersede or delete content.
- `manage_memory` (Manage memory): Change files (a skill's page and its reference files), schema, sharing, imports, repairs, connections, media, or collection and plan structure when no other tool fits; can overwrite, supersede or delete content; can send data to or fetch data from outside your memory; also starts exports.
- `transfer_memory` (Cancel or discard an import, or request an export): Cancel or discard an import, or request an export of this Evermatter Cloud memory; can overwrite, supersede or delete content.

## Recordings and voices

Evermatter starts no recording. It transcribes the audio that a person saves, and it names speakers only from voices that the account owner enrolls. A person who saves a recording of other people, or enrolls another person's voice, tells them first.

## Surface support

Skills and the remote MCP connector carry the portable operating contract. Trusted lifecycle hooks support Claude Code and Cowork; they do not run in Claude Chat. Hooks request native MCP activation rather than injecting a context packet.

## Release notes

Adds Evermatter's lifecycle hooks and skills to an Evermatter connection your account already has, such as a self-hosted server or a separately added connector, without bundling a second MCP server. Hooks support activation, governed capture and local continuation on supported Claude Code and Cowork installations.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)

## Claude lifecycle hooks

To install this plugin in Claude Code, run `/plugin install evermatter-self-hosted --marketplace substrate-systems/evermatter`. On supported Cowork/Claude Code surfaces, trust the plugin's command hooks through the normal client approval flow. They invoke canonical Python scripts directly and require a real `python3` executable on the execution host; Python dependencies are not installed by this package. Hooks use only the admitted MCP connection. Retrieval requests context activation; capture asks the assistant to preserve governed outcomes. Neither bypasses the live server's write policy. A tool-result hook reads each Evermatter tool result to learn your saved involvement level and to see which saves landed. Local hooks inspect the client transcript and workspace metadata for cadence and structural continuation, keeping bounded state in `CLAUDE_PLUGIN_DATA`, not inside the versioned package. Hook logs contain metadata only, not prompt or assistant snippets. Hooks do not execute in Claude Chat. The hooks learn the involvement level of your Evermatter account when the assistant reads your instructions or changes the level, and keep it for a day. If you never chose a level, they use the one that the server reports. Until the first such reply, and from a day after the last one, they hold no level and do not guess: each prompt gets a text that sends the assistant to your saved level, and no save is asked for. In a conversation longer than a day, that can last until the assistant reads your instructions again. Earlier versions of this plugin did guess: with no level they acted at the one in this machine's Evermatter settings, or at `balanced`, so they could ask for a save after a commit or a push. The hooks keep the level in the plugin's data folder. They refuse it when that folder, or one above it (except a sticky one, such as `/tmp`), gives write access to everyone, to a group that is not your private one, or through an access list, when another account owns it, or when a symbolic link is on its path. They then never learn the level and ask for no save, unless the environment variable `EVERMATTER_PROMINENCE` sets a level, and no message says so. To correct it, take that write access away or make the folder yours, or give Claude Code a configuration folder whose path holds no link. At `balanced` the capture check runs after a turn that lands work (a commit, push, merge, pull request or a file handed over). At `maximal` it runs after each substantial reply, within a short per-session cooldown, and a few typed turns are enough to ask for an episode record even when nothing landed.
