# Let a local install take a file

## Why

A person who runs Evermatter on their own computer cannot keep a picture, a PDF or another binary file through their assistant. The assistant holds the file as a path. `save_source` and `save_evidence` with `upload` refuse the call there, because an upload is bound to a signed-in login, and a local install has none. The facts are saved and the file itself is lost. The same call works on a server with a sign-in and on Cloud.

## What Changes

Three parts, each released on its own:

1. **A local HTTP server without a sign-in issues uploads.** Its route for the bytes exists already.
2. **A stdio server takes the bytes over this computer's own address.** While an upload is open, it listens on `127.0.0.1` at a free port and serves the upload's routes and nothing else. The assistant sends the file with the same step as everywhere.
3. **The person can send the file from a page at the same address.** So a client without a shell, and Windows without `sh`, can keep a file too. This part needs the server half of `take-a-file-by-link` and starts after it.

The same texts change in two more points, for every upload. The assistant compares the hash in an upload's status with its file's before it calls the file kept. An address or a ticket that was copied with a mistake is copied again, once, before a new upload is asked for.

## Impact

- `upload_handoff.py`, `held_uploads.py`, `file_routes.py`, `server.py`, `server_transfer.py`, which keeps its routes, and two new modules: `local_uploads.py` for the two callers, and `stdio_uploads.py` for the listener.
- The refusal that says a connection cannot take a file by its path stays for the callers that have no way yet: REST, library calls and the command line.
- `references/tools.md`, `references/upload-block.md` and `docs/capture-original-files.md`. The description of the `upload` field is true for a local install as it stands.
- It replaces the earlier draft of a copy line for stdio.

## Known limit

On a computer that several people use, another user can see the ticket in the list of running commands while a send runs. With it they can put a wrong file in place of the right one and learn where it was stored. They can read no page, and when the file they send is already stored, the answer names the title and place of that page. A local install has no upload today, so this is new there. The document on local installs says so.

## Non-goals

- A file above one request. Files in parts need a login that outlives the process, and neither local caller has one. The limit is 100 MiB, so a long recording does not fit. The refusal names the limit and speaks of no parts. A later change may raise it: the limit is that of a proxy, and a local address has none.
- `upload_files` and imports over stdio. They hand out a file to use later, and a stdio server can end before that.
- A server in a container or on another machine whose loopback address the sender cannot reach. The reply says that the file is not kept.
- A sign-in for local installs.
