## Why

An agent that runs on the same machine as a stdio server, and holds a file only as a path, cannot keep that file. `save_source` and `save_evidence` with `upload={path}` refuse it, because the upload handoff needs a verified HTTP session. A text file can go inline. A PDF, an image or any other binary file is lost to memory, unless the person adds an HTTP connection.

## What Changes

- Over stdio, for the local owner, a first `upload` call runs the save's own validation and replies "The file is not kept yet." with one copy line. The line copies the file into a private drop folder of the server.
- The agent runs the line and sends the same call again. That call finds the copy and saves its exact bytes, and its reply is the save's ordinary reply.
- The server opens no path that a call names. It reads only its own drop folder.
- The reply states the size limit, and says what to tell the person when the line cannot run: the file is not saved.
- Every other caller without a verified session keeps the refusal, and so does a server on native Windows.

## Existing parts

A save already takes a held file, and `held_uploads.hold` copies and hashes a stream. What is missing is a way for bytes to reach the server without its HTTP listener. `evermatter attach` needs that listener. An in-process `evermatter <operation>` cannot replace it: a store-mode vault accepts commits only from the serving process, and the agent's shell lacks the server's settings.

## Capabilities

### Modified Capabilities

- `attachment-source-ingestion`: what `save_source` with `upload` does over stdio, and the statement of the stdio limit.
- `client-artifact-preservation`: the same for `save_evidence`.

## Impact

- `src/evermatter/upload_handoff.py`: the stdio reply. One new module for the drop folder.
- The `upload` field's description, the skill's `references/tools.md`, `docs/capture-original-files.md` and the generated copies.

## Non-goals

- A client with no shell, a container that the shell cannot reach, a sandbox that denies the folder, and native Windows. The file is not kept there, and the agent is told to say so.
- A file above the limit of one request. It needs an HTTP connection, which sends parts.
- `upload_files`, archives, imports, and more than one file in a call.
