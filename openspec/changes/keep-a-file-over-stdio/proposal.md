## Why

An agent that runs on the same machine as a stdio server, and holds a file only as a path, cannot keep that file. `save_source` and `save_evidence` with `upload={path}` refuse it, because the upload handoff needs a verified HTTP session. A text file can go inline. A PDF, an image or any other binary file is lost to memory, and the person must add an HTTP connection to keep it.

The same two tools over HTTP already answer such a call with one line for the agent's own shell. The client's shell permission decides whether the file may be read, and the server never opens a path that the model chose.

## What Changes

- Over stdio, for the local owner, an `upload` call runs the save's own validation and replies with one line for the agent's shell. The reply has the HTTP reply's shape: "The file is not kept yet.", the run instruction and the line.
- The line runs a new command, `evermatter keep-file`, with the interpreter and the vault of the server that answered. The command reads the file, keeps its exact bytes and runs the same save in its own process. It needs no listener, token or network.
- The command prints one plain outcome sentence and exits 0 only when the save committed. A failed save says that the file is not kept, and why.
- A second run of the same line returns the first run's outcome and saves nothing twice.
- The server still opens no path from a tool call. A caller that is not the local stdio owner keeps the refusal that names the inline argument.

## Existing parts

`evermatter <operation>` already runs a save in-process as the local owner, through `product_invoke`, but no save operation takes a local file. `held_uploads` already keeps exact bytes, and its `job_binding` serves a caller with no client session. `evermatter attach` needs the HTTP listener, and `evermatter save` takes only links. The new command joins the first two; it adds no store, ticket or protocol.

## Capabilities

### Modified Capabilities

- `attachment-source-ingestion`: what `save_source` with `upload` answers over stdio, and the `keep-file` command.
- `client-artifact-preservation`: the same answer for `save_evidence`.

## Impact

- `src/evermatter/upload_handoff.py`: the stdio reply and its line.
- `src/evermatter/__main__.py` and one new module for the command.
- The `upload` field's description, the skill's `references/tools.md`, and the generated copies.

## Non-goals

- A stdio client with no shell. It keeps the refusal, which says that the file is not saved.
- `upload_files`, archives, imports and more than one file in a call.
- A shell that does not run on the server's machine, and shells without POSIX quoting.
