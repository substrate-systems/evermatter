# Evermatter

For an Evermatter account: connects Grok Build to Evermatter. At the `maximal` involvement level, hooks also ask for saves.

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

1. Remove any older Evermatter entry from your Grok Build MCP settings, so Grok Build holds one connection.
2. If you ran Evermatter's `install-hook` for Claude Code, run `uvx evermatter@0.263.0 install-hook --client claude --uninstall`, or set `hooks = false` under `[compat.claude]` in `~/.grok/config.toml`. Grok Build runs the Claude Code hooks too, so each check would run twice.
3. Run `grok plugin install substrate-systems/evermatter@v0.263.0#plugins/cloud/generated/grok --trust`.
4. Open your project in Grok Build and trust the folder with `/hooks-trust`. Grok Build runs a plugin's hooks only in a folder that you trust. `/plugins` shows whether `evermatter` is on.
5. Sign in to your Evermatter account when Grok Build asks. Check the account shown on the sign-in page before approving access.

Then chat normally. When something is worth keeping, ask Evermatter to remember it; in a new chat, ask about what you saved or where you left off.

For example:

- "Where did we leave off on this project, and what changed?"
- "What have we decided, and what evidence supports it?"
- "Review this work and preserve the conclusions that matter."

Give the assistant the information to save or name the project you mean. Evermatter can also help during ordinary work according to your chosen settings. It does not automatically import every old conversation.

## Data handling

MCP tool arguments, including user turns sent to `recall_context`, reach the authenticated Evermatter service. Reads return authorized account content; successful writes persist governed memory in that account. OAuth selects the account. This package reaches Evermatter through that admitted MCP connection and, for a file that is saved, through an upload that the connection opens. It does not import a local vault or share authorization between accounts. Your AI provider also processes the conversation and tool results under its policies.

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

Skills and the remote MCP connector carry the portable operating contract. Lifecycle hooks support Grok Build. They check saves; recall rests on the skill and the server's instructions, because no Grok Build hook can add text before a turn.

## Release notes

Brings Evermatter's memory and knowledge skills and tools to Grok Build, with hooks that ask for a missing save or an episode record at the `maximal` involvement level. Below `maximal`, saving rests on the skill and the server's instructions, as recall does at every level. Connect an existing Evermatter account through OAuth.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)

## Grok Build hooks

Recall rests on the Evermatter skill and the server's instructions, because no Grok Build hook can add text before a turn. The hooks check saves. A prompt hook notes that you typed a turn, and adds and stores no text. A tool-result hook reads each Evermatter tool result to learn your saved level and to see which saves landed. A Stop hook acts only when a turn ends normally and no earlier stop hook is running it again. The hooks keep bounded state in `GROK_PLUGIN_DATA`, not inside the versioned package. Hook logs contain metadata only. The commands run through a shell with `python3`, so use macOS, Linux or WSL. Grok Bot and bots built on the xAI API do not load plugins; they reach Evermatter through its MCP connection and its instructions only.

Grok Build also runs the hooks in your Claude Code settings. If Evermatter's `install-hook` put hooks there, each check runs twice until you do the step in Getting started.

The hooks learn the involvement level of your Evermatter account when the assistant reads your instructions or changes the level, and keep it for a day. Below `maximal`, saving rests on the Evermatter skill and the server's instructions. From `balanced` on, the Stop hook also has a check for files that finished helpers report and nothing proves kept. That check has not run on a real Grok Build yet, so do not count on it. It keeps a private file list beside the transcript. At `maximal` the capture hook counts the turns that you typed. After a few of them without an episode record it asks the assistant to save one. Each ask that you leave without a record doubles the turns needed before the next ask, and an episode record saved through an Evermatter tool resets the count. At `maximal` it also asks for a missing save after a substantial reply, within a short per-session cooldown. A prompt that Grok Build starts itself, for a schedule, a finished background task or a subagent, does not count as a turn.

## Updating

1. Run `grok plugin install substrate-systems/evermatter@v0.263.0#plugins/cloud/generated/grok --trust`, or with the tag of a newer release if one exists.
2. Check in `/plugins` that the plugin is still enabled.

