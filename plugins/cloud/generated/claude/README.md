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

MCP tool arguments, including user turns sent to `recall_context`, reach the authenticated Evermatter service. Reads return authorized account content; successful writes persist governed memory in that account. OAuth selects the account. This package reaches Evermatter only through that admitted MCP connection. It does not import a local vault or share authorization between accounts. Your AI provider also processes the conversation and tool results under its policies.

## What runs, reads and sends

- **Runs:** nothing. The plugin holds text, settings and an icon. It has no script and no hook, shows no
  command to run and installs nothing.
- **Reads:** nothing by itself. The skills tell the assistant what to keep from your chat. The assistant reads only what
  you share with it or let it open in your client. The plugin asks for no password and no key.
- **Sends:** everything goes through the MCP connection that you signed in to. That is text from the chat and each file
  that your client attaches to a save. It goes because you ask, or, while silent saving is on in your Evermatter
  settings, without being asked: a receipt that you share, for example, or a report that it writes for you.
- **Does not send:** a file that your client cannot attach. The assistant tells you that the file is not kept yet, and
  gives you a link to a page where you pick the file and send it yourself, or the link to your Evermatter Home page,
  where you add it. `upload_files` in the list below serves other Evermatter editions. One of those, on the project's
  GitHub page, can send such a file itself.
- **Writes:** nothing on your machine by itself. The assistant can keep working notes in your client's own files.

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

The skills carry the operating rules. This public directory package contains skills and a remote MCP connection, without scripts or lifecycle hooks.

## Release notes

Ships skills and the remote MCP connection for Claude Chat, Cowork and Claude Code, without scripts or hooks. A file that the client cannot attach you send yourself, by a link or on your Evermatter Home page. Connect an existing Evermatter account through OAuth.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)
