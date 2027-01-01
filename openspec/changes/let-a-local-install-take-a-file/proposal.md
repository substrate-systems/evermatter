# Let a local install take a file

## Why

A person who runs Evermatter on their own computer cannot keep a picture, a PDF or another binary file through their assistant. The assistant holds the file as a path. `save_source` and `save_evidence` with `upload` refuse the call there, because an upload is bound to a signed-in login, and a local install has none. The facts are saved and the file itself is lost. The same call works on a server with a sign-in and on Cloud.

## What Changes

1. **A local HTTP server without a sign-in issues uploads.** The upload is bound to the running server itself. Its route for the bytes exists already. This part ships alone.
2. **A stdio server takes the bytes over this computer's own address.** While an upload is open, it listens on `127.0.0.1` at a free port and serves the upload's routes and nothing else. The assistant sends the file with the same step as everywhere.
3. **The person can send the file from a page.** The upload's page opens at the same address, so a client without a shell, and Windows without `sh`, can keep a file too.

## Impact

- `upload_handoff.py`, `held_uploads.py` and `server.py`, and one new module for the listener. `server_transfer.py` keeps its routes.
- The refusal that says a connection cannot take a file by its path stays for the callers that have no way yet: REST, library calls and the command line.
- The `upload` field's description, the skill's `references/tools.md` and `docs/capture-original-files.md`.
- It replaces the earlier draft of a copy line for stdio, which needed a second call and left out clients without a shell, Windows and large files.

## Non-goals

- A server in a container or on another machine whose loopback address the sender cannot reach. The reply says what to tell the person.
- A sign-in for local installs.
