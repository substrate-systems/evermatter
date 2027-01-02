# Importing a folder or archive

Use this when the person wants existing files in the managed root: a folder, a ZIP or a notes
export. Adoption never changes an original, and the person keeps their own copy in every route. A
file whose bytes the vault already holds is not stored again, and a re-run writes nothing.
`read_instructions(topic="imports.file")` lists the fields of each import operation. To copy a few
chosen files, use the import rows in [tools](tools.md#intent-to-call) instead.

## Cloud prerequisites

Call `observe_transfer(action="import_handoff")` first. In `routes`, take the `home_url` of the entry whose `kind` is
`browser`. It opens the person's
signed-in Home page, where they choose "Add files", or "Add", and pick files, a folder,
a ZIP or an export. Skip the `cli` entry: it needs a program that this plugin does not ship. `open_import` shows an
import that is not finished yet: read its progress first and agree with the person whether to continue it.
Run no command for an import, install nothing, and never upload a folder's files yourself.

## Flow

1. Give the person the `home_url` of the `browser` route. They add the files there. When the page says that
   the files do not fit, tell the person, and keep the source folder.
2. Wait until the import, or its first window, reads `done`. On Cloud, poll `observe_transfer`.
   `inspect_memory(operation="imports.status")` lists each landed window's ID.
3. File it. A cell that was asked to file, or that has seen any `imports.file` call on the stage,
   finishes it by itself. Read `inspect_memory(operation="imports.status", arguments={"path": "<stage path>",
   "view": "filing"})` until `state` is `done`.
   - `state` is `working` (a `note` says that an agent's `imports.file` calls are filing the stage;
     the cell files it itself if they stop), `parked` (with the `stop` code and `needs`), `done` or
     `discarded`. `unknown` means the cell has no record of the stage, never zero files. A parked
     stage resumes on a later `imports.file` call or a restart. A parked stage with no `needs` and a
     reason that says the cell will try again resumes by itself: take no action. A `done` view lists
     in `left_out` the members that were not filed, by reason; tell the person. When it is `truncated`,
     the call in its `note` lists the next ones. `left_out.files` of them are files; the others are
     items of an app export, its unread rest or an unfinished pass over photo sidecars. `exports` has
     one row for each export format, over all its files: the `items` found and, at `done`, how many
     are `in_vault`. Tell the person these numbers with the words in `item_names`,
     or with `label` when that is null; `progress` counts files.
   - `manage_memory(operation="imports.file", arguments={"path": "<stage path>", "wait": false})`
     registers the stage under your login, which resumes one whose login ended, and files nothing
     in the call.

   To file at once, call `manage_memory(operation="imports.file", arguments={"path": "<stage path>"})`. Add `collection` when
   the person names one. While the reply says `filing: "working"`, call again with the same `path`
   and the reply's `continuation`. Stop at `done` or `stopped`. The server plans, applies and
   finishes each page itself, and retries a failed file once.
   - A repeat with the same `path` carries on the same import and unpacks nothing again.
   - When filing stops for space, tell the person. Call again with the `continuation` once space is
     free. An archive stays held unless the reply says it was not kept.
   - When filing stops for another reason, report the reason and the progress counts. Files already
     filed stay filed. A refused archive must be fixed, packed and added again on the Home page.
   - The reply's `person` list names what only the person can do. Do none of it without asking.
4. Use the step path when the folder has own-note rules or the person wants hidden files filed:
   `imports.file` applies neither. Call `imports.start` on the stage, then `imports.select`,
   `imports.plan`, `imports.apply` and `imports.finish`. Each ends early when the budget is spent or
   another write waits for the vault (`stop_reason`). While a reply carries a `continuation`, call
   the same action again with it, until `finish` reports `phase: "done"`; its `user_summary` and
   `next_actions` say so when it has stopped. While a reply carries `next_after`, call
   `imports.start` again with `after` set to it, then repeat this step.
   - A folder of the person's own notes can become notes. Ask which folders hold them; never guess
     from file names. Give that folder the rule `{"path": ..., "adopt_as": "note", "note_type": ...}`,
     with a `note_type` that `inspect_memory(operation="schema.inspect", arguments={"subject": "note-types"})`
     lists as compiled, and `project` or `domain` where that type needs one. Each file keeps its
     Source and gets a draft note that cites it. A draft is not live; promote it after review.
5. Report the whole import from the reply's summary and progress counts, then the residual: the
   files still staged, by reason. On the step path, read the residual only from the last page's
   finished `finish` (`phase: "done"`). The last page's own result describes that page only, never
   the import. Review those files with the person.
6. Read `inspect_memory(operation="imports.status")`. A figure that reads `unknown` is not zero:
   while the file limit is unknown, do not say whether a file fits. Tell the person to keep the
   source folder while status says to keep it.
7. Discard the stage only after the person agrees, once for a series of windows.
   - Cloud: `transfer_memory(action="import_discard", import_id="<id>", confirm=true)` deletes the
     stage for good.
   - Personal server: no Evermatter command discards a stage. The person deletes it by hand.
   - A discard keeps a record of each member that was not filed or verified.
   - A Cloud discard that does not finish shows as pending cleanup. Read the window's status:
     apply pending renames or move each file, and keep the source. The cell retries the discard
     itself, so another discard changes nothing. Keep the source until the window reads `discarded`.
   - When a window's record cannot be read, no tool discards it. Keep the source, tell the person and
     leave the stage; only the Cloud operator can remove it.
8. Acknowledge residual paths only when the person confirms they no longer need them:
   `manage_memory(operation="imports.acknowledge", arguments={"import_id": "<id>", "paths": ["<path>"]})`.
   Acknowledged paths stop counting toward keeping the source. No tool undoes it.

## Stops

- A stop for space holds even when the reply carries a `continuation`. The next apply stops at the
  same chunk until the volume has room. Tell the person, and continue once space is free.
- A file over the adoption ceiling stays staged and appears in the residual.
- A file that changed after the plan is refused, and its neighbours still file.

## Interrupted apply

When an apply or `imports.file` call is interrupted, the data may have committed without its reply.
Keep the original folder, the stage, the run and the original call until recovery settles their
state. A connector refresh does not repair the server.

1. Read `inspect_memory(operation="imports.status", arguments={"run_id": "<run>"})`. Expect a compact
   summary with counts, the plan, a `revision` and the interruption state.
2. For details, read `view="outcomes"` with `limit` and that `revision`, carrying `next_offset` as
   `offset`. Other views are `inventory`, `selection`, `plan` and `stale`. A row under
   `omitted` with `ROW_SHORTENED` names the fields that the page shows only in part. `view="filing"` is not a run view: it takes the
   stage `path` and no `run_id` (step 3 of the flow).
3. If the status changed while you paged, read the summary again and restart the detail pages.
4. Repeat the interrupted call exactly once, with its account, client, arguments, original
   `continuation` and idempotency key. Expect `filing: "working"` with a fresh `continuation`.
   Never substitute a continuation from a status reply, and never change retry filters.
5. Follow the new continuation as normal. If the replay returns only a committed reply, read the
   summary again for the current phase.

While another writer holds the call, wait for it, then retry the exact identity. When the server
cannot prove the original scope or custody, keep the run and stage, and report the code, the server
version and the run to the operator. Never start another run, change the identity, force the import
or discard the stage to get past it. Recovery confirms filing and custody; `finish` still reports
recall coverage and pending extraction.

## What adoption leaves staged

- A file filed as an artifact loses its staged copy once its managed-root copy matches.
  `consume=false` on `imports.start` keeps every staged copy.
- A text file loses its staged copy at `finish`, once its Source page holds the exact text. It keeps
  the copy while its note is owed, and the residual lists it as pending.
- A text file also keeps its copy when `finish` finds a difference. Then the staged copy may be the
  only exact one, or it changed after the plan. Review it with the person; never discard it
  unreviewed.
- When `finish` runs short of time, it reports the rest as unchecked. Review those with the person;
  a finished run takes no second `finish`.
- A folder made by hand in the stage area is never consumed.

Report the coverage from `finish`, including what was refused or is pending, and then the residual.
