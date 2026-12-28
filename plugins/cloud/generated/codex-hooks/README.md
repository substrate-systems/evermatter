# Evermatter

For an Evermatter account: connects Codex to Evermatter and adds automatic recall and capture.

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

1. Remove any Evermatter MCP server entry from your Codex `config.toml`.
2. Remove the Evermatter plugin from the OpenAI directory, if you installed it, so Codex holds one connection.
3. If you ran `install-hook --client codex`, run `uvx evermatter@0.263.0 install-hook --client codex --uninstall`.
4. Run `codex plugin marketplace add substrate-systems/evermatter --ref v0.263.0 --sparse .agents/plugins --sparse plugins/cloud/generated/codex-hooks`.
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

Skills and the remote MCP connector carry the portable operating contract. Trusted lifecycle hooks support Codex. Hooks request native MCP activation rather than injecting a context packet.

## Release notes

Brings Evermatter's memory and knowledge skills and tools to Codex, with trusted lifecycle hooks for automatic recall, governed capture and local continuation. Connect an existing Evermatter account through OAuth. Trust the hooks in `/hooks` after each install or update.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)

## Codex lifecycle hooks

Codex asks you to trust each hook in `/hooks` the first time, and again after every update. The hooks invoke canonical Python scripts directly and require a real `python3` executable (`py -3` on Windows) on the execution host; Python dependencies are not installed by this package. Hooks use only the admitted MCP connection. Retrieval requests context activation; capture asks the assistant to preserve governed outcomes. Neither bypasses the live server's write policy. A tool-result hook reads each Evermatter tool result to learn your saved involvement level and to see which saves landed, including saves made from a code-mode script. Local hooks inspect the client transcript and workspace metadata for cadence and structural continuation, keeping bounded state in `PLUGIN_DATA`, not inside the versioned package. Hook logs contain metadata only, not prompt or assistant snippets.

The hooks learn the involvement level of your Evermatter account when the assistant reads your instructions or changes the level, and keep it for a day. If you never chose a level, they use the one that the server reports. Until the first such reply, and from a day after the last one, they hold no level and do not guess: each prompt gets a text that sends the assistant to your saved level, and no save is asked for. In a conversation longer than a day, that can last until the assistant reads your instructions again. At `balanced` the capture check runs after a turn that lands work (a commit, push, merge, pull request or a file handed over). At `maximal` it runs after each substantial reply, within a short per-session cooldown, and a few typed turns are enough to ask for an episode record even when nothing landed. At `balanced` and `maximal`, the Stop hook also has a check for files that finished helpers name and no recorded save covers. That check has not run on a real Codex CLI yet, so do not count on it.

## Updating

1. Run `codex plugin marketplace remove evermatter`.
2. Run `codex plugin marketplace add substrate-systems/evermatter --ref v0.263.0 --sparse .agents/plugins --sparse plugins/cloud/generated/codex-hooks`, or with the tag of a newer release if one exists.
3. Run `codex plugin add evermatter@evermatter`.
4. Open `/hooks` and trust the Evermatter hooks again, because all five hooks return as untrusted after an update.

