# Tools beyond the core table

Read this when the intent table in `SKILL.md` names no call for the work. Before the first
use of a tool, `read_instructions(topic="<tool>")` lists its fields and one example. Where a tool takes `preview`, send
`preview=true` first: it shows the change and writes nothing.

## Intent to call

| Intent | Call | Rule or home |
|---|---|---|
| List the folders or files under a path | `list_pages(folder="<folder>")` | Read-only |
| Add or replace a text file of an owner skill | `save_skill_file(skill="<skill>", file="<name>.md", text="<text>")` | The skill's main page goes through `create_note` and `edit_note` |
| Rename or move a page | `move_page(page="<from>", new_path="<to>")` | `preview=true` shows it first; inbound links follow. For many pages see [vault care](vault-care.md) |
| Delete a file or folder | `delete_page(page="<path>")` | Moves it to the trash. Prefer `supersede_note` for a changed conclusion ([supersession](supersession.md)) |
| See or restore deleted files | `list_pages(show="deleted")`, then `restore_page(trash_path="<entry>")` | |
| Give a Source another kind or domain | `move_page(page="<source>", kind="<kind>", subject="<domain>", reason="<why>")` | `preview=true` shows it first |
| Find the pages that link to a page | `find_linked_pages(show="linking_here", page="<page>")` | |
| Find pages that a page should link to | `find_linked_pages(page="<page>", show="related")` | |
| Resolve or create an entity | `find_entity`, then `create_entity` | [engagement](engagement.md), [writing](writing.md) |
| Read values from a CSV, TSV or JSON data file | `query_data_file(file="<file>", filters=[{"column": "<name>", "op": "gt", "value": 0}])` | Search finds the dataset's card, and the card names the file. Search never reads the rows |
| See how a subject's pages changed over time | `show_history(of="subject", subject="<subject>")` | `read_page(page=..., part="history")` for one page |
| Draft a note from unprocessed Sources | `read_page(page="<title>")` | `list_review_items(queue="unprocessed_sources")` lists them; write the note with `create_note` |
| Look at a stored image, a video or a recording | `download_files(pages=["<title>"])` | This plugin shows no picture or frame of its own. [Recover a stored original](#recover-a-stored-original) |
| Check or repair media transcription | `check_progress(of="recording", id="<recording>")`; `transcribe_recording(recording="<recording>", run="first")`; `run="retry"` after fixing the recorded reason; `run="again"` with `languages` when a finished transcript is wrong | These queue work and do not wait for it. Only `run="again"` replaces a finished transcript; the old text stays on a linked page |
| Read or change the saved engagement level | `memory_settings` with no arguments; `change` or `reset` | Change it only on the user's explicit request ([engagement](engagement.md)) |

## Keep a file that has no file handle

Put a file attached to the chat in `files` of `save_source` or `save_evidence`, by the path or name you see, and skip
this section unless the answer says that no address came. With a shell, keep one file on your disk in the two steps below.
For a file that only the person has, or with no shell, use "Give the person a link". Several files at once
and an archive import keep the `upload_files` sequence below.

1. Call `save_source` or `save_evidence` with `upload={path}` and the save arguments you would pass
   for a kept file: `title` and `source_kind` for `save_source`, `scope` and `category` for
   `save_evidence`. `path` is the file's absolute path, starting with `/`; expand `~` yourself.
2. Send the file with the upload block, which [upload-block](upload-block.md) holds with its run command. The
   reply carries `send.url` and `send.ticket` and no command. Copy the block once to a private file,
   then run the run command with those two values in single quotes and the file's absolute path.
   Add the lane and the file name only for a call that takes a lane, such as `upload_files`. Repeat the
   `outcome` of the answer that the block prints, and name no step. If the block exits 3, say that Evermatter
   could not be reached, and in the same answer give the person the reply's `page` link, or its `home_url`. If it exits 4, the server refused every route the upload has: say that
   this server cannot take a file this large yet. A refusal on exit 1 names its own remedy: follow that. If the outcome is unknown or an earlier
   attempt may have saved the file, read `check_progress(of="upload", id="<diagnostics.status>")` before you answer. Do not measure or hash the file
   yourself, and leave the file's hash and size out of the answer.

A `send` with no `ticket` comes from a server that needs an update: tell the person so and send
nothing. When the client blocks the shell, say that you could not save the file because the client
blocked the upload, and name no step of the upload. Send neither the file nor its text in another way
yourself; add only that the person can add it on their own: through `home_url` where the reply has it, or by a
page link if they ask for one.

For one file, use the sequence below only when an older server refuses the `upload` argument.
A held upload works on a personal server and on Evermatter Cloud.

1. Choose the lane by what the file is for: `source` for material to reason from, `evidence` for proof.
2. Read the file's SHA-256, exact size in bytes, and name without its folder.
3. Call `upload_files` with `expected_sha256`, `size_bytes`, `filename`, and the lane from step 1.
   For proof, include `scope` and `category`, always both, to save on arrival and skip step 6. The lane `source`
   takes neither.
   If the service refuses the file name, retry without `size_bytes` or `filename`. A ticket with no `size_bytes`
   keeps the default one-request limit: for a larger file, give `size_bytes` and the name again.
   For several files, call once with `uploads`: up to eight items, each with `filename`, `size_bytes` and
   `expected_sha256`. Give no top-level `filename` or `size_bytes` with it. Lane, `scope`, `category` and a
   `description` beside `uploads` apply to all; an item's own `description` wins. The reply lists one ticket per file in `tickets`, in the order given, or issues none
   and says why, such as too little room for the files together.
4. The reply's `send.ticket` is a secret: never print it or put it in a message. It works for one
   send within fifteen minutes; a file sent in parts resumes from the block's private record after that.
5. Send the bytes with the upload block ([upload-block](upload-block.md)): the reply's `send.url` and
   `send.ticket` in single quotes, the file's absolute path, then the lane you passed in step 3 (never the
   reply's) and the file's name as the person gives it. For a batch, send each file with its own `tickets`
   entry, in the order given.
   With the CLI, `evermatter attach <file> --handoff-file handoff.json --root <dir>` (CLI only) takes
   the reply saved as JSON; a sandbox can install it with `pip install evermatter==0.268.0`.
   A file larger than one request goes in parts, which the block does by itself. Add no other field:
   the service refuses it. A refusal that says the upload still works means nothing was kept and the
   ticket came back: fix the cause and send again, up to five sends. A refusal that says the upload is
   used, or any send after the file arrived, needs a new `upload_files` call. Proof with `scope` and
   `category`, and a Source without `hold`, is saved as its last part arrives: read the reply's `status`
   until it says `saved`, and skip step 6. Otherwise the block's answer carries the held `file` or the
   committed `receipt`, and the step 6 save of a large file can take a while.
6. Check that each send reply says `held`, with the digest and size of the file, or that the committed
   receipt carries the same digest and size. Then pass its `file`
   object unchanged, in the same session and within the hour:
   `save_source(title="<title>", source_kind="<kind>", files=[file], options={"expected_sha256": "<digest>"})`,
   or `save_evidence(scope="<scope>", category="<category>", files=[file])`, where `file` is that object.
7. Tell the person the file is kept only when the save's receipt names the stored file and its hash
   matches the digest. The upload reply proves a temporary hold, not custody.
8. If a held file will not be saved, release it with `cancel_uploads(uploads=["<held-upload reference>"])`.

Every upload and download reply carries `if_transfer_fails`: read it before you report a failed send
or link. Evermatter answered the call, so it is up; never report it as down.

### Give the person a link

Use this when only the person has the file, or when this app has no shell and no networked sandbox to
send it. Pass a file that the app holds in `files`, and a text file that you read as text, whole. Those need no link.

1. Make the link now, in the same turn: a link that you only offer keeps nothing. Call `save_source` or `save_evidence`
   with `upload={}` and the save's usual arguments. When a reply to `upload={path}` already holds a `page` link, use that
   one and make no second call. If an older server
   refuses that, call `upload_files` with the lane `evidence`, `scope` and `category`, which keeps the file as proof.
2. In the same answer, give the person the reply's `page` link and say that the file is not kept yet. They open it on the
   device that has the file, and pick the file there. The link takes one file, and it works for a limited time.
3. When the person says that the file is sent, do the reply's `status` step. The file is kept only when that
   step reads `saved`. When its answer holds `next`, do that step too: a picture's meaning is part of the save.
4. When the person wants the link to stop working and no file came by it, call
   `cancel_uploads(uploads=["<the reply's status name>"])`.

When the reply holds a `home_url` and no `page`, no upload was opened. Give the person that Home page: they choose
"Add files" there, and the file is kept only when the filing reads `done`. A file that is
too large for the link goes where the reply's step says: on Evermatter Cloud, to their Home page.

Offer no link by yourself for a send that the client or the person refused. Say at most that the person can add
the file, and how. When no way fits, tell the person that the original was not kept. Only an attached
file reaches a sandbox; an image pasted inline does not. A local client with a local token can run
`evermatter attach <file> --lane source` (CLI only) and pass the printed handle in `files`.

A chat app often sends a re-encoded copy of a photo without its camera metadata. Send the original
file when the capture time or place matters.

## Save a page, document or audio file by its address

`save_source(title, url)` with no `content`, `files` or `options` fetches a public address and files
what it finds. Never retype what a link holds, and never fetch it yourself.

1. Find the item's `https` address with your own web search first. Evermatter fetches an address; it
   does not search. An address over 2048 characters is refused: remove its tracking parameters.
2. Call `save_source(title="<title>", url="<address>")`. Add `source_kind` only to replace the
   default kind.
3. Repeat the reply's `user_summary` to the person, then follow its `outcome`.
4. `saved`: the original is kept, and `text` is `ready`, `pending` (extraction runs later) or `none`.
   Tell the person which.
5. `saved_link_only`: only the link and the note are kept, for the reason in `reason`. Never say the
   content was saved.
6. `already_saved`: a Source already holds the content, and nothing was fetched.
7. `still_working`: the fetch continues after the call ends. Call `read_page(page="<ref>")` later, once.
   Never poll it in a loop.
8. `refused`, `failed` or `unclassified`: nothing was saved, unless `user_summary` says that the save is not
   confirmed. Follow `next_step`. A feed's reply lists up to five `episodes`; save one with its `enclosure_url`.
9. A page that needs the person's login is never fetched here. Save it with the person's own browser
   (the next section), or save the text with `content` and keep `url`.

## Recover a stored original

1. Call `download_files(pages=["<title of the stored file or its page>"])`, up to eight pages.
2. A file has no link when the reply gives none, or gives a `link` that is not a web address, such as a
   blocked-credential notice. Never pass such a value on. If the file holds `fetch`, go to step 4.
   Name the page, say that this file has no link, and say what the person can do: on Evermatter Cloud,
   "Export everything" under "Your data" on their Home page holds every
   stored original, when Home offers it; on a personal server, the reply's `path` names the file in their memory
   folder.
3. A personal server: give the person the reply's link, which opens in any browser. Compare the file's size and
   SHA-256 with the reply before you say it is back.
4. On Evermatter Cloud, fetch the file yourself only if you need its contents for the task or the person asks for
   it on this computer. If they only want the file, give just the link. With no link, say so as step 2 does.
   When the file holds `fetch` and your shell has network and `curl`, follow "Fetch a saved file" in
   [the upload block](upload-block.md). Never show the person a `fetch` value.
5. Otherwise give the person the link. It opens while they are signed in: if it asks for sign-in, they sign in, and
   only if the download does not start do they open the link again.
