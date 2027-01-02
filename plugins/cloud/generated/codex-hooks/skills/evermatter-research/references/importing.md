# Importing a folder or archive

Use this when the person wants existing files in the managed root: a folder, a ZIP or a notes
export. Adoption never changes an original, and the person keeps their own copy in every route. A
file whose bytes the vault already holds is not stored again, and a re-run writes nothing.
To keep a few chosen files, use
[tools](tools.md#keep-a-file-that-has-no-file-handle) instead.

## Cloud prerequisites

Call `observe_transfer(action="import_handoff")` before you send local files to Evermatter Cloud.
Read `open_import` and the returned routes. The `cli` route is a value, and no reply carries a command.
Write the command yourself, pinned to this package's release, with the absolute path of the folder or
ZIP that the person names:
`uvx evermatter@0.268.0 cloud import <folder>`. It opens the sign-in itself, so it needs no
other value, and `uvx` runs it with no global install. Cloud imports need no local vault or service.

Check that `uvx` and `age` are on `PATH` before you start the command. `uvx` comes with
[uv](https://docs.astral.sh/uv/getting-started/installation/), and
[age](https://github.com/FiloSottile/age#installation) has its own instructions. Use the official
instructions for the current platform when either is missing.

An unpinned `uvx` command can reuse a cached CLI, and a connector refresh does not update it, so
always keep the `@0.268.0` pin. After a CLI fix ships, run the command again with the fixed
release. Keep the other arguments and the existing checkpoint.
[uv's tool-version guidance](https://docs.astral.sh/uv/concepts/tools/#tool-versions)
explains pinned versions.

The CLI opens its own browser sign-in, even when the connector is already signed in. Explain this
before you start, and have the person authorize the same Cloud account. Keep the background
command's output available while sign-in and filing continue. If another import is open, read its
progress first and agree with the person whether to resume or cancel it.

## Flow

1. Send the files to the server. Never retype or paste file contents. Pick the route by server and
   client:
   - Personal server, client with a shell or a networked sandbox: send the folder as one archive with
     `upload_files` and the lane `import`, then send the archive with the upload block
     ([upload-block](upload-block.md)), the reply's `send.url` and `send.ticket`, the lane `import` and the
     archive's name. `read_instructions(topic="upload_files")` gives the three steps.
   - Personal server, shell on its machine: run `evermatter import <folder>` (CLI only). It copies the
     folder into a stage and prints its path.
   - Personal server, client with neither a shell nor a sandbox: give the person
     `evermatter import <folder>`.
   - Evermatter Cloud with a shell: start the pinned `cloud import` command in the background, never in the
     foreground. It can run for hours. A folder larger than the cell's room goes as several windows,
     each an ordinary import with its own ID. The folder is encrypted before it leaves the machine.
     The command files each window once it lands, and never discards. It also asks the cell to
     finish filing each window, so a stop or an exit of the command leaves no landed window unfiled.
     `--label` names where the files came from, and the Sources record it. Read its output for window
     IDs and filing stops. With `--no-file`, it only uploads, and you file each window in step 3.
     With `--no-wait`, it uploads and asks the cell to file, and makes no `file` call itself.
     Until the command finishes, the members it has not sent exist only at the source.
   - Evermatter Cloud without a shell: give the person the pinned `cloud import` command or the Home link. For
     a folder larger than the room, give only the command. Never upload the files yourself.
2. Wait until the import, or its first window, reads `done`. On Cloud, poll `observe_transfer`.
   `check_progress(of="folder_import")` lists each landed window's ID.
3. File it. A cell that was asked to file, or that has seen any `file_import` call on the stage,
   finishes it by itself. Read `check_progress(of="folder_import", id="<stage path>")` until `state` is `done`.
   - `state` is `working` (a `note` says that an agent's `file_import` calls are filing the stage;
     the cell files it itself if they stop), `parked` (with the `stop` code and `needs`), `done` or
     `discarded`. `unknown` means the cell has no record of the stage, never zero files. A parked
     stage resumes on a later `file_import` call or a restart. A parked stage with no `needs` and a
     reason that says the cell will try again resumes by itself: take no action. A `done` view lists
     in `left_out` the members that were not filed, by reason; tell the person. When it is `truncated`,
     the call in its `note` lists the next ones. `left_out.files` of them are files; the others are
     items of an app export, its unread rest or an unfinished pass over photo sidecars. `exports` has
     one row for each export format, over all its files: the `items` found and, at `done`, how many
     are `in_vault`. Tell the person these numbers with the words in `item_names`,
     or with `label` when that is null; `progress` counts files.
   - `file_import(path="<stage path>", wait=false)`
     registers the stage under your login, which resumes one whose login ended, and files nothing
     in the call.

   To file at once, call `file_import(path="<stage path>")`. Add `collection` when
   the person names one. While the reply says `filing: "working"`, call again with the same `path`
   and the reply's `continuation` in `more`. Stop at `done` or `stopped`. The server plans, applies and
   finishes each page itself, and retries a failed file once.
   - A repeat with the same `path` carries on the same import and unpacks nothing again.
   - When filing stops for space, tell the person. Call again with the `continuation` once space is
     free. An archive stays held unless the reply says it was not kept.
   - When filing stops for another reason, report the reason and the progress counts. Files already
     filed stay filed. A refused archive must be fixed, packed and uploaded again.
   - The reply's `person` list names what only the person can do. Do none of it without asking.
4. `file_import` files no hidden file and turns no file into a note. When the person wants either, say that another connected
   app can do it, and leave those files staged.
5. Report the whole import from the reply's summary and progress counts, then the residual: the
   files still staged, by reason. Review those files with the person.
6. Read `check_progress(of="folder_import")`. A figure that reads `unknown` is not zero:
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
8. This plugin cannot mark files as no longer needed. Tell the person which files are left, so that they decide.

## Stops

- A stop for space holds even when the reply carries a `continuation`. The next apply stops at the
  same chunk until the volume has room. Tell the person, and continue once space is free.
- A file over the adoption ceiling stays staged and appears in the residual.
- A file that changed after the plan is refused, and its neighbours still file.

## An interrupted call

When a `file_import` call ends without a reply, the files may have been saved. Keep the original folder, the stage and the
call. Read `check_progress(of="folder_import")`, then repeat the same call once with its original `more`. When it still gives no
result, report the code to the operator of the server. Never start another import or discard the stage to get past it.

## What adoption leaves staged

- A file filed as an artifact loses its staged copy once its managed-root copy matches.
- A text file loses its staged copy at `finish`, once its Source page holds the exact text. It keeps
  the copy while its note is owed, and the residual lists it as pending.
- A text file also keeps its copy when `finish` finds a difference. Then the staged copy may be the
  only exact one, or it changed after the plan. Review it with the person; never discard it
  unreviewed.
- When `finish` runs short of time, it reports the rest as unchecked. Review those with the person;
  a finished run takes no second `finish`.
- A folder made by hand in the stage area is never consumed.

Report the coverage from `finish`, including what was refused or is pending, and then the residual.
