## Why

Two directory reviews refused Evermatter for one reason: a server reply hands the agent text to run.

- The Claude plugin directory refused the plugin with "Loads code or instructions from outside the plugin: instructions fetched at run time and then executed or followed".
- The Claude connector review refused the connector with "runs script text returned by a server, incl. upload/download commands".
- The OpenAI package carries the same text, so it faces the same refusal.

The text comes from three places today.

- An upload reply returns `send.shell`, a line that fetches a sender script from the server, checks its digest and runs it with `sh -c`.
- `upload_files` returns `shell` and `cli` lines, and a `recipe` link to documentation on a mutable branch.
- A Cloud download reply returns `next_step`, the image-view error names a command, and the gateway's import reply returns an unpinned `uvx` argument list.

The resubmission needs a release that ships by 2026-12-24.

## What changes

- Every upload, download and import reply returns values and never a command or script text. An upload reply carries `send = {url, ticket, path, part_bytes}`, plus `page` where the lane has a send page. No reply carries `shell`, `cli`, `argv`, `run` or `recipe`.
- The skill package holds one fixed client of about 1 KB. It is written in POSIX `sh` and `curl` and speaks tus 1.0.0. It hashes the file, creates a session or reopens the record kept under the ticket's hash, sends parts from the server's offset, reads the state and prints the reply's `outcome`. It serves every file size on one path.
- Packaging fills the block's protocol constants from `src/evermatter/upload_sessions.py`, so each constant lives once.
- The served sender script, its routes on the cell and the gateway, its digest pin and the `sender` entry of `infra/contracts/cloud-upload-sessions-v1.json` are retired. The one-request inline Cloud line is retired with them.
- A cell with upload sessions off refuses `upload` when it issues the reply. The `outcome` says that the cell cannot take a file upload yet.
- Cloud downloads and imports name a pinned `uvx evermatter@<exomem-release>` command in skill text. No server reply returns it.
- A session opens for every ticket the upload tools issue, whatever the file's size. A login that is not the owner's opens one for a file within one request's cap.
- The gateway answers its own upload refusals with a JSON body that leads with `outcome`, so the block prints one sentence from every reply.
- The Claude editions of the plugin run the same mutable-install lint that the OpenAI edition runs.

Deferred to the next batch: a browser page that sends in parts, for clients with no shell. It spans another repository and would miss the date. Until it ships, a client with no shell keeps `files` and `page` as today.

## Capabilities

### Modified capabilities

- `client-artifact-preservation`: replies return values, and one packaged block sends every upload in parts. The served sender, the inline Cloud line and the sender's own exits are retired. A cell with sessions off refuses at issue.
- `attachment-source-ingestion`: a save-bound call returns `send` values and no line.
- `local-client-ingress`: the part-refusal report belongs to the block.
- `cloud-transfer-tools`: the status and import views return values and a Home URL, never an argument list.
- `cloud-plugin-distribution`: the upload block ships as skill text, and every Claude edition passes the mutable-install lint.

## Depends on

This change modifies requirements that earlier active changes add. Archive these first, in this order: `send-large-uploads-in-parts`, `keep-a-sandbox-file-in-one-step`, `add-cloud-upload-sessions`, `add-cloud-transfer-tools` and `productize-cloud-plugin-distribution`. Until they archive, `openspec validate` reports an info line for each modified requirement that they add. Their open proof tasks that name the served line pass to this change's proof (task 8.2).

## Impact

- `src/evermatter/upload_handoff.py`, `server_transfer.py`, `upload_sessions.py`, `commands.py`, `public_tools.py` and `public_surface.py`: replies, session admission and tool text.
- `src/evermatter/upload_sender.sh`: deleted.
- `src/evermatter/package_skills.py` and `cloud_plugins.py`: fill the block and run the lint on every edition.
- `src/evermatter/_scaffold/_Schema/references/`: the block, `tools.md` and `importing.md`.
- `infra/contracts/cloud-upload-sessions-v1.json`, the gateway and the Cloud runbook: the sender is removed.
- Tests: `test_upload_send_line`, `test_one_step_upload`, `test_one_step_upload_cloud`, `test_large_upload_in_parts`, `test_cloud_upload_sessions`, `test_agent_upload_handoff`, `test_import_upload`, `test_cloud_original_download` and the tool schema fixtures.

## Non-goals

- A browser page that sends in parts.
- A change to the GiB cap, the 24-hour session life, the 900-second ticket life or the part size. They stay configuration and constants.
- A change to `evermatter attach`, the one-request `/upload` route or the send page.
