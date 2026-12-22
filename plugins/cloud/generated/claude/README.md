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

MCP tool arguments, including user turns sent to `recall_context`, reach the authenticated Evermatter service. Reads return authorized account content; successful writes persist governed memory in that account. OAuth selects the account. This package reaches Evermatter through that admitted MCP connection and, for a file that is saved, through an upload that the connection opens. It does not import a local vault or share authorization between accounts. Your AI provider also processes the conversation and tool results under its policies.

## What runs, reads and sends

- **Runs:** one script, `skills/evermatter/scripts/upload-block.sh`, when the assistant keeps a file and the client
  allows the command. It keeps a file because you ask, or, while silent saving is on in your Evermatter settings,
  without being asked: a file that you share, such as a receipt, or one that it makes for you. The script needs `sh`
  and `curl`. The plugin has no hooks, installs nothing and downloads no code.
- **Reads:** the file that it keeps. The script reads no password, key or token from your machine.
- **Sends:** that file, to the upload address that your signed-in connection gave for it, with a ticket that works for
  that upload only. The address must use HTTPS or be on your own computer, and the script follows no redirect.
  Everything else goes through the MCP connection.
- **Writes:** a private folder in your system's temporary folder, so that a cut upload can resume. The script removes
  its record there when the upload settles.

## What the tools do

Most Evermatter tools only read your memory. These tools change something in your account. Each line says what the tool does and where it can reach:

- `create_note` (Create note): Save a conclusion as a note, or a method assistants should follow as type skill.
- `add_observation` (Add observation): Add one line (an observation) to an existing note.
- `edit_note` (Edit note): Change a note with one action; can overwrite, supersede or delete saved content.
- `supersede_note` (Supersede note): Replace a changed conclusion, keeping the old note linked and readable; can overwrite, supersede or delete saved content.
- `save_source` (Save source): Keep original material unchanged; while silent saving is on, also keep each file that you show, without being asked; can send data to or fetch data from outside your memory.
- `save_evidence` (Save evidence): Keep proof as append-only evidence in the turn it arrives: text with a name, files, or upload={path}; can send data to or fetch data from outside your memory.
- `save_episode` (Save episode): Save a recap of this session: what was worked on, decided, left open or said.
- `upload_files` (Upload files): Send files, or an archive to import, into your memory; can send data to or fetch data from outside your memory.
- `download_files` (Download files): Get the original files of pages back out of memory.
- `cancel_uploads` (Cancel waiting uploads): Cancel files you sent in this session that were never saved, and free their space.
- `add_record` (Add record): Add a row to a Records collection: something that happened or is tracked, such as a purchase.
- `edit_record` (Edit record): Change fields of one Records row; can overwrite, supersede or delete saved content.
- `add_plan_item` (Add plan item): Add to a plan.
- `edit_plan_item` (Edit plan item): Edit a plan item; can overwrite, supersede or delete saved content.
- `decide_review_item` (Decide review item): Decide a review item.
- `memory_settings` (Memory settings): See and change how Evermatter works for the person, and what it is doing for them now.
- `manage_memory` (Manage memory): Change files (a skill's page and its reference files), schema, sharing, imports, repairs, connections, media, or collection and plan structure when no other tool fits; can overwrite, supersede or delete saved content; can send data to or fetch data from outside your memory; also starts exports.
- `transfer_memory` (Cancel or discard an import, or request an export): Cancel or discard an import, or request an export of this Evermatter Cloud memory; can overwrite, supersede or delete saved content.

## Recordings and voices

Evermatter starts no recording. It transcribes the audio that a person saves, and it names speakers only from voices that the account owner enrolls. A person who saves a recording of other people, or enrolls another person's voice, tells them first.

## Surface support

The skills carry the operating rules. This public directory package contains skills, one upload script and a remote MCP connection, without lifecycle hooks.

## Release notes

Ships skills, the remote MCP connection and one upload script for Claude Chat, Cowork and Claude Code, without hooks. The skills hold their own rules, and nothing installs a package. Connect an existing Evermatter account through OAuth.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)
