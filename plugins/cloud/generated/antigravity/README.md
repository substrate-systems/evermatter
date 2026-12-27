# Evermatter

For an Evermatter account: connects Antigravity to Evermatter and adds automatic recall and reminders to save. It needs Antigravity CLI 1.5.22 or App 2.38 or newer.

Evermatter is living memory and knowledge for your AI assistants, not a dump of chat history. It preserves decisions, sources, evidence, relationships, plans, and useful conclusions as organised knowledge you can revisit, correct, and build on.

As you work, Evermatter helps your assistant bring relevant context forward, connect ideas, identify what has changed, and preserve lasting outcomes when your settings and assistant support it. Answers can point back to the notes and evidence behind them. Outdated information can be reviewed or superseded instead of silently piling up.

Pick up projects in another conversation or across supported AI assistants connected to the same Evermatter account. Evermatter does not automatically import your past conversations or access arbitrary files on your device. Connect an existing Evermatter account; registration, invitations, and billing are handled separately on the website.

## Getting started

1. Remove any older Evermatter entry from your MCP server settings, so Antigravity holds one connection.
2. Delete the rule file `~/.gemini/config/rules/evermatter.md`, if you made it, so the Evermatter rule does not load twice.
3. In the CLI, run `agy plugin install https://github.com/substrate-systems/evermatter/tree/v0.262.0/plugins/cloud/generated/antigravity`. This needs `git`, and can take a few minutes without a message.
4. Without `git`, or for the App, download `evermatter-antigravity.zip` from the release `v0.262.0` at https://github.com/substrate-systems/evermatter/releases and unpack it into an empty folder named `evermatter`. Then run `agy plugin install <folder>`, or copy the folder into `~/.gemini/config/plugins/` for the App.
5. Run `agy plugin list` and check that `evermatter` is enabled.
6. Open the MCP server list, select `evermatter` and choose Authenticate. Check the account shown on the sign-in page before approving access. If the CLI asks for an authorization code, copy it from that page and paste it there.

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

Skills and the remote MCP connector carry the portable operating contract. An always-on rule and lifecycle hooks support the Antigravity CLI and App. The rule requests native MCP activation rather than injecting a context packet.

## Release notes

Brings Evermatter's memory and knowledge skills and tools to the Antigravity CLI and App, with an always-on rule for automatic recall. Hooks add your saved involvement level, remind the assistant to save after work that landed, and from `balanced` on name files that a subagent wrote and nobody kept. At `maximal` they also ask for an episode record after a few turns without one. The hooks were tested in the CLI and not yet in the App. Connect an existing Evermatter account through OAuth. Needs CLI 1.5.22 or App 2.38.

Publisher: Substrate Systems OÜ.

[Documentation](https://evermatter.ai/docs) · [Privacy policy](https://evermatter.ai/privacy) · [Terms of service](https://evermatter.ai/terms) · [Support](https://evermatter.ai/support)

## Antigravity rule and hooks

The hooks were tested on Antigravity CLI 1.6.3. They have not been tested in the App. Antigravity CLI 1.5.22 or App 2.38 sends the root conversation key that the hooks need. On an older client the hooks do nothing. For an older client, create `~/.gemini/config/rules/evermatter.md` with `trigger: always_on` in its front matter, put the text of `rules/AGENTS.md` from this archive under it, and do not install the plugin, so the rule loads once.

The always-on rule, `rules/AGENTS.md`, carries the recall instruction on every turn. It tells the assistant to read your saved involvement level from `read_instructions` before its first recall or save in a conversation, and to recall and save nothing unasked until it has the level. At `off` it recalls only when you ask. Your own Antigravity rules, skills and settings come before the rule and before any Evermatter reply. A subagent may load the rule too, and disabling the plugin removes it.

A message hook runs before each call of the model. It adds text only in the root conversation, and only what is new there: the level, once it is known and when it changes, and a reminder that waited for your next message. A tool-result hook reads each Evermatter tool result, a subagent's included, to learn your saved level and to see which saves landed. A Stop hook acts only when a turn of the root conversation ends with no tool call: a cancelled turn, an error, a call limit and a subagent's stop record nothing and ask for nothing. It reads what Antigravity's own log of the conversation gained, and from `balanced` on it also names files that a subagent wrote and nothing proves kept. For that check it computes a digest of a file that a reply names. A command in the background does not silence it. The hooks keep bounded state in `~/.gemini/evermatter-hooks`, in a folder for each connection, keyed on the root conversation; it holds the paths and digests of those files. Hook logs contain metadata only. The commands call `python3` with a relative path, so use macOS, Linux or WSL. Evermatter's tools load eagerly, which puts their definitions into every request.

The hooks learn the involvement level of your Evermatter account when the assistant reads your instructions or changes the level, and keep it for a day. Until the first such reply they hold no level and ask for no save. At `off` they add the level and nothing else. At `balanced` the capture check runs after a turn that lands work (a commit, push, merge, pull request or a file handed over). At `maximal` it runs after each substantial reply, within a short per-session cooldown, and a few typed turns are enough to ask for an episode record even when nothing landed. A message from the client itself, such as a task notification, does not count as a typed turn. A scheduled prompt can count, because Antigravity gives the hook only its text.

When Antigravity shortens a long conversation, the text that the hooks added is gone. They add it again before the second model call that follows, because no hook runs before the first. The rule stays in force the whole time.

In a scripted run (`agy -p`) a reminder leads to a second answer, and both are printed. Set `EVERMATTER_CAPTURE_NUDGE_DISABLE=1` for the script to turn the reminders off.

## Updating

1. Run the install line again with the newer release in place of `v0.262.0`. It replaces the plugin and keeps the sign-in, the settings and the hook state.
2. Run `agy plugin list` to check that `evermatter` is enabled.

