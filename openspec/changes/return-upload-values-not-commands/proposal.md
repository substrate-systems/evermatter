## Why

A plugin directory refuses a plugin for one verified reason: a server reply hands the agent text to run, so the agent executes instructions that the server decides at run time. The plugin and the connector both carry that pattern, in the commands that upload, download and import replies return.

- A directory reads the plugin's own text and cannot read what a server returns later.
- The OpenAI package carries the same text, so it faces the same refusal.

The text comes from these places today.

- An upload reply returns `send.shell`, a line that fetches a sender script from the server, checks its digest and runs it with `sh -c`.
- `upload_files` returns `shell` and `cli` lines and a `recipe` link to documentation on a mutable branch.
- A Cloud download reply returns `next_step`, which a `read_instructions` goal also tells the agent to run, and the image-view error names a command.
- The gateway's import view returns `cli_argv`, `argv_folder` and `argv_zip`, which are unpinned argument lists.
- Refusal texts, tool descriptions and the `read_instructions` goals name commands to run.

This change fixes that upload and download cause only. The causes are not all settled.

- A directory may give more reasons than the one above.
- The plugin's probable blocker is the wording of `read_instructions` and `read_page`, which tell the agent to follow rules it reads from the server. D8 of this change handles that wording.
- The pinned `uvx` command of D5 is an open question for the Claude rule. The OpenAI lint is no evidence for it.

The release that carries this change must ship by 2026-12-24.

## What changes

- Every upload, download and import reply returns values and never a command or script text. An upload reply carries `send = {url, ticket}`, plus `page` where the lane has a send page. No reply carries `shell`, `cli`, `argv`, `run` or `recipe`.
- No server text on the upload, download and import paths names a command to run: not a reply, a `reason` or `outcome` value, an error message, a tool description or a `read_instructions` goal. Other served commands stay out of scope.
- The skill package holds one upload block in a fenced code block of a reference `.md`. It is written in POSIX `sh` and `curl`, and it has two branches. The ticket picks the route: a ticket with a lane goes in one request, whatever the file's size, and a resumable ticket goes in parts. A save-bound ticket sends a file within one request's limit in one request, and a larger file goes in tus 1.0.0 parts that resume. For it the block falls back to one request only when the server refuses parts, and sends a file in parts when a one-request send meets a 413. The agent copies the block from the plugin's own text into a private file once, then runs it with arguments.
- The skill text writes each full command. Each server value enters a command as one single-quoted word that the block checks first. The agent's text or the person names the file.
- The block prints the server's final JSON as it is. The agent reads `outcome` from it. A distinct exit code says that the host could not be reached.
- A cell with sessions off takes a file within one request's limit. The gateway refuses a larger file with a 413 and an `outcome`, and the block exits with a distinct code once it has tried every route its ticket has.
- A download reply drops `next_step` and keeps `link`, and no reply carries a download command. Cloud imports and downloads name pinned `uvx evermatter@<exomem-release>` commands in skill text, and no server reply returns them. The download command takes each reply's `link` as a `--link` option, under one sign-in for the whole request. The listed Claude edition names neither command.
- The gateway answers its own upload refusals with a JSON body that leads with `outcome`, and its import and status views return values only.
- The Claude editions of the plugin run the same mutable-install lint that the OpenAI edition runs.

The served sender script and its routes stay in this release, so a line issued before a cell moves keeps working. A follow-up change removes them after the fleet runs this release.

Deferred to the next batch: a browser page that sends in parts, for clients with no shell. It spans another repository and would miss the date. A connector-only agent with no skill gets no command. It sends a file on its disk in a request of its own where it can (`send-a-file-with-the-connector-alone`). Where it cannot, the person adds the file on their Home page on Cloud. D7 of the design says what holds for a file above the limit of one request. Such a client keeps `files` and `page` as today. A direction for a follow-up is a short-lived download ticket that the packaged block fetches with `curl`; D7 lists what is open. Until then an agent fetches a Cloud original only where its shell has `uvx` and a browser on the same computer; every other agent gives the person the reply's link. Agents on a personal server keep downloads.

## Capabilities

### Modified capabilities

- `client-artifact-preservation`: replies and server text return values and no command; one block with two branches sends every upload; the inline Cloud line and the sender's own exits are retired; the sender route stays for one release.
- `attachment-source-ingestion`: a save-bound call returns `send` values and no line.
- `local-client-ingress`: the refused-part report belongs to the block.
- `cloud-transfer-tools`: the status and import views return values and a Home URL, never an argument list.
- `cloud-plugin-distribution`: the upload block ships as skill text in every edition except the listed Claude edition, which ships no uploader, and every Claude edition passes the mutable-install lint.
- `skill-loading`: the listed Claude edition holds its rules itself and has no compact fallback.

## Depends on

This change modifies requirements that eight earlier active changes add or modify. Archive them first, in this order: `send-large-uploads-in-parts`, `keep-a-sandbox-file-in-one-step`, `add-cloud-upload-sessions`, `add-cloud-media-store`, `replace-agent-tool-surface`, `rename-agent-surfaces-to-evermatter`, `add-cloud-transfer-tools` and `productize-cloud-plugin-distribution`.

This change archives after `productize-cloud-plugin-distribution`, so its task 8.3 stays open past this delivery. Until they archive, `openspec validate` reports an info line for each modified requirement that they add. Their open proof tasks that name the served line pass to this change's proof (task 8.2).

## Impact

- `src/evermatter/upload_handoff.py`, `server_transfer.py`, `commands.py`, `operation_entries.py`, `public_tools.py` and `public_surface.py`: replies, refusal texts, tool text and goals.
- `src/evermatter/package_skills.py` and `cloud_plugins.py`: fill the block and run the lint on every edition.
- `src/evermatter/cloud_download_client.py`: take the replies' links. `directory_edition.py`: the listed edition keeps the link alone.
- `src/evermatter/_scaffold/_Schema/references/`: the block, `tools.md` and `importing.md`.
- The gateway: refusal bodies, and the import and status views.
- Tests: `test_upload_send_line`, `test_one_step_upload`, `test_one_step_upload_cloud`, `test_large_upload_in_parts`, `test_cloud_upload_sessions`, `test_agent_upload_handoff`, `test_import_upload`, `test_cloud_original_download` and the tool schema fixtures.

## Non-goals

- A browser page that sends in parts.
- Removing the sender script and its routes. The follow-up does it.
- A change to the GiB cap, the 24-hour session life, the 900-second ticket life, the one-request limit or authority for restricted logins. Parts stay owner-only, as today.
- A change to `evermatter attach`, the one-request `/upload` route or the send page.
