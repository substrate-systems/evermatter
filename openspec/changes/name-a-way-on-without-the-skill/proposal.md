## Why

An upload reply carries values and never a command. The packaged skill holds the upload block that sends the file. An app that has only the connector has no skill, so the reply gives it a step that it cannot take: it looks for the block, asks `read_instructions` for it, gets an error, and stops. The file is not kept, and the person hears no next step.

A way on exists already. On Evermatter Cloud, a person adds files on their Home page. On a self-hosted server, an Evidence ticket with a destination has a page to send the file from.

## What Changes

- Every upload reply names, right after its send step, what an app does that has no shell, no network or no skill. On Cloud the step names a file that the app holds first, passed in `files`, then the whole text in the call, then the person's Home link, where they choose "Add files". It says that such a file is not kept yet, and that it is kept only when the filing reads `done`.
- On a self-hosted server the step gives the reply's own page when it has one. Otherwise it says that this app cannot send the file, and names what works: a file handle, the text in the call, or the call that returns a page. That page keeps a file as proof, so the reply to a Source upload says so.
- Cloud's refusal of the `import` lane names the Home link too, and says that a folder is picked on a computer.
- `read_instructions` answers the topic `upload-block`, also written `upload block`, and `send a file` with the same ways, instead of an error.
- One module holds these words. The plugin edition without an upload block uses the same ones.

No reply gets a command or a script, and the `send` values stay as they are.

## Capabilities

### Modified Capabilities

- `client-artifact-preservation` says what an upload reply gives an app that cannot send the file.
- `agent-bootstrap-contract` says what `read_instructions` answers for the upload block.

## Impact

`file_routes.py` (new), `upload_handoff.py`, `public_surface.py`, `cloud_origin.py`, `directory_edition.py`, the skill's tool reference and their tests. A step named `no_send` or `page` follows the send step, so a client finds a later step by its name and not by its place. No stored format changes.
