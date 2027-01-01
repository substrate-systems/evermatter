# Let a local install take a file

## Why

A person who runs Evermatter on their own computer cannot keep a picture, a PDF or another binary file through their assistant. The assistant holds the file as a path. `save_source` and `save_evidence` with `upload` refuse the call there, because an upload is bound to a signed-in login, and a local install has none. The facts are saved and the file itself is lost. The same call works on a server with a sign-in and on Cloud.

## What Changes

Three parts, each released on its own:

1. **A local HTTP server without a sign-in issues uploads.** Its route for the bytes exists already.
2. **A stdio server takes the bytes over this computer's own address.** While an upload is open, it listens on `127.0.0.1` at a free port and serves the upload's routes and nothing else. The assistant sends the file with the same step as everywhere.
3. **The person can send the file from a page at the same address.** So a client without a shell, and Windows without `sh`, can keep a file too. This part needs the server half of `take-a-file-by-link` and starts after it.

## Impact

- `upload_handoff.py`, `held_uploads.py`, `server.py`, and one new module for the listener. `server_transfer.py` keeps its routes.
- The refusal that says a connection cannot take a file by its path stays for the callers that have no way yet: REST, library calls and the command line.
- The `upload` field's description, `references/tools.md`, `references/upload-block.md` and `docs/capture-original-files.md`.
- It replaces the earlier draft of a copy line for stdio.

## Non-goals

- A file above one request on a local HTTP server. Files in parts are for the owner's own login, and the service key is not one. The server names the limit, as it does today.
- `upload_files` and imports over stdio. They hand out a file to use later, and a stdio server can end before that.
- A server in a container or on another machine whose loopback address the sender cannot reach. The reply says that the file is not kept.
- A sign-in for local installs.
