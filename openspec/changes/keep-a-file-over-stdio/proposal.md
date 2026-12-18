## Why

An agent that runs on the same machine as a stdio server, and holds a file only as a path, cannot keep that file. `save_source` and `save_evidence` with `upload={path}` refuse it, because the upload handoff needs a verified HTTP session. A text file can go inline. A PDF, an image or any other binary file is lost to memory, unless the person adds an HTTP connection.

Over HTTP the same call answers with one line for the agent's own shell. The client's shell permission decides whether the file may be read, and the server never opens a path that the model chose. Stdio can offer the same two steps.

## What Changes

- Over stdio, for the local owner, an `upload` call runs the save's own validation, records the save privately and replies with one shell line. The reply has the HTTP reply's shape: "The file is not kept yet.", the run instruction and the line.
- The line uses only standard shell tools. It copies the file into a private drop folder that the server made for this call, then waits for the outcome and prints it.
- The stdio server takes the copy, keeps its exact bytes and commits the save itself, through the code that saves an HTTP upload on arrival. No second process writes to the vault.
- The line exits 0 only when the save committed. A second run prints the first run's outcome.
- The reply also says what to tell the person when no shell can run the line: the file is not saved.
- The server still opens no path from a tool call. Every other caller without a verified session keeps the refusal, and so does a server on native Windows.

## Existing parts

`server_transfer._save_bound_on_arrival` commits a held file with its bound save inside the serving process, and `held_uploads.hold` copies and hashes a stream. Both serve unchanged. What is missing is a way for bytes to reach the server without its HTTP listener. `evermatter attach` needs that listener. An in-process `evermatter <operation>` cannot replace it: a store-mode vault accepts commits only from the serving process, and the agent's shell lacks the server's settings.

## Capabilities

### Modified Capabilities

- `attachment-source-ingestion`: what `save_source` with `upload` answers over stdio, how the server takes the file, and the statement of the stdio limit.
- `client-artifact-preservation`: the same answer for `save_evidence`.

## Impact

- `src/evermatter/upload_handoff.py`: the stdio reply and its line. One new module for the drop folder.
- The `upload` field's description, the skill's `references/tools.md`, `docs/capture-original-files.md` and the generated copies.

## Non-goals

- A client with no shell, a server in a container that the shell cannot reach, and native Windows. The file is not kept there, and the agent is told to say so.
- `upload_files`, archives, imports, and more than one file in a call.
